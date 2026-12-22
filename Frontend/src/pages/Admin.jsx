import { useState, useEffect } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import api from '../services/api';
import { useI18n } from '../i18n';
import AdminDashboard from './AdminDashboard';
import FloorPlanMap from '../components/FloorPlanMap';

const pathToView = (pathname) => {
  if (pathname.startsWith('/admin/alerts')) return 'alerts';
  if (pathname.startsWith('/admin/add')) return 'add';
  if (pathname.startsWith('/admin/users')) return 'users';
  if (pathname.startsWith('/admin/equipments')) return 'equipments';
  if (pathname.startsWith('/admin/floor-attribution')) return 'floor-attribution';
  if (pathname.startsWith('/admin/nodes')) return 'nodes';
  return 'dashboard';
};

const Admin = () => {
  const { t, locale } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const view = pathToView(location.pathname);

  // Alerts State
  const [alertes, setAlertes] = useState([]);
  const [error, setError] = useState('');
  const [selectedAlertId, setSelectedAlertId] = useState(null);
  const [wsConnected, setWsConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState(null);
  // Id de l'alerte dont le menu de statut est ouvert (un seul à la fois).
  const [openStatusMenuFor, setOpenStatusMenuFor] = useState(null);
  // Filtre d'affichage : 'active' (défaut, sans bruit historique), 'resolved'
  // (l'historique seul) ou 'all' (les deux mélangés). Les alertes résolues
  // restent en BDD — ce filtre est purement visuel.
  const [alertFilter, setAlertFilter] = useState('active');

  // Add Object State
  const [salles, setSalles] = useState([]);
  const [types, setTypes] = useState([]);
  const [marques, setMarques] = useState([]);
  const [fonctionnalitesDispo, setFonctionnalitesDispo] = useState([]);

  // Types toujours proposés dans le dropdown, même si la BDD est vide.
  // Types et Marques par défaut (proposés même si la BDD est vide)
  const TYPES_PAR_DEFAUT = ['Ordinateur', 'Imprimante', 'Scanner', 'Projecteur', 'Réseau', 'Contrôle accès', 'Écran', 'Serveur', 'Capteur', 'Capteur de mouvement', 'Caméra'];
  const MARQUES_PAR_DEFAUT = ['HP', 'Canon', 'Dell', 'Cisco', 'Epson', 'Lenovo', 'Logitech', 'SAMSUNG', 'ViewSonic'];
  const [formData, setFormData] = useState({
    nom_marque: '', nom_model: '', type_objet: '', description: '', mac_adresse: '', ip_adress: '', id_salle: '', pos_x: null, pos_y: null, photo: null, fonctionnalites: []
  });
  const [newFonc, setNewFonc] = useState('');
  const [selectedEtage, setSelectedEtage] = useState(0);
  const [etages, setEtages] = useState([]);


  const markAllAlertsRead = () => {
    // Idempotent côté backend : on peut le rappeler aussi souvent qu'on veut.
    // À chaque rafraîchissement de la liste sur /admin/alerts, on re-flagge
    // les nouvelles alertes comme vues — sinon elles raniment le badge rouge
    // alors que l'admin est *en train* de les regarder.
    api.post('/admin/alertes/mark_all_read')
      .then(() => {
        try { window.dispatchEvent(new CustomEvent('admin:alerts:read')); } catch { /* noop */ }
      })
      .catch(() => { /* silencieux */ });
  };

  const fetchAlertes = (autoMarkRead = false) => {
    // On récupère TOUTES les alertes (actives + résolues) — le filtre visuel
    // se fait côté front. Les résolues ne sont plus supprimées : elles restent
    // dans l'historique consultable.
    api.get('/admin/alertes')
      .then(res => {
        setAlertes(res.data);
        if (autoMarkRead) markAllAlertsRead();
      })
      .catch(err => setError(err.response?.status === 403 ? t('admin.forbidden') : t('admin.error')));
  };

  useEffect(() => {
    if (view === 'alerts') {
      fetchAlertes(true);
    }
    if (view === 'add') {
      if (salles.length === 0) api.get('/salles').then(res => setSalles(res.data)).catch(() => { });
      if (types.length === 0) api.get('/types').then(res => setTypes(res.data)).catch(() => { });
      if (marques.length === 0) api.get('/marques').then(res => setMarques(res.data)).catch(() => { });
      if (fonctionnalitesDispo.length === 0) api.get('/fonctionnalites').then(res => setFonctionnalitesDispo(res.data)).catch(() => { });
      if (etages.length === 0) api.get('/search/filters').then(res => setEtages(res.data?.etages || [])).catch(() => { });
    }
  }, [view, t, salles.length, types.length, marques.length, fonctionnalitesDispo.length]);

  // WebSocket temps réel : rafraîchit la liste d'alertes dès qu'un objet change de statut
  useEffect(() => {
    const apiBase = api.defaults.baseURL || 'http://127.0.0.1:8000';
    const wsUrl = apiBase.replace(/^http/, 'ws') + '/ws/statuts';
    let ws;
    let retryTimer;

    const connect = () => {
      try {
        ws = new WebSocket(wsUrl);
        ws.onopen = () => setWsConnected(true);
        ws.onclose = () => {
          setWsConnected(false);
          retryTimer = setTimeout(connect, 3000);
        };
        ws.onerror = () => {
          try { ws.close(); } catch { /* noop */ }
        };
        ws.onmessage = (evt) => {
          try {
            const data = JSON.parse(evt.data);
            if (data.event === 'subscribed') return;
            setLastEvent(data);

            const isAlertEvent = data.event === 'alert';
            // Sur la page Alerts : on rafraîchit la liste pour TOUT changement
            // (statut ou alerte) puisqu'ils peuvent affecter ce qui est affiché,
            // ET on auto-marque comme lu — l'admin regarde la page en direct.
            if (view === 'alerts') {
              fetchAlertes(isAlertEvent);
              return; // pas besoin d'incrémenter le badge, l'admin les voit
            }
            // Hors page Alerts : seuls les vrais events 'alert' incrémentent
            // le badge. Les transitions de statut (Disponible/Occupé) sont
            // ignorées — elles ne créent pas d'alerte par elles-mêmes.
            if (isAlertEvent) {
              try { window.dispatchEvent(new CustomEvent('admin:alerts:new')); } catch { /* noop */ }
            }
          } catch { /* ignore non-JSON */ }
        };
      } catch {
        retryTimer = setTimeout(connect, 3000);
      }
    };

    connect();
    return () => {
      clearTimeout(retryTimer);
      if (ws) {
        ws.onclose = null;
        try { ws.close(); } catch { /* noop */ }
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view]);

  const deleteAlerte = async (id, e) => {
    e?.stopPropagation();
    try {
      await api.delete(`/admin/alertes/${id}`);
      setAlertes(prev => prev.filter(a => a.id_alerte !== id));
      setSelectedAlertId(null);
      // Le compteur navbar n'a pas de WS pour les suppressions — on force un
      // refetch immédiat plutôt que d'attendre les 20s de polling.
      try { window.dispatchEvent(new CustomEvent('admin:alerts:new')); } catch { /* noop */ }
    } catch {
      setError(t('admin.error'));
    }
  };

  // Ferme le menu de statut quand on clique ailleurs ou qu'on appuie sur Echap.
  useEffect(() => {
    if (openStatusMenuFor === null) return;
    const onDocClick = (e) => {
      if (!e.target.closest('[data-status-menu]')) setOpenStatusMenuFor(null);
    };
    const onKey = (e) => { if (e.key === 'Escape') setOpenStatusMenuFor(null); };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [openStatusMenuFor]);

  // Met à jour le statut de l'objet lié à une alerte directement depuis la page
  // Alertes — utile quand l'admin veut basculer un objet en Quarantaine/Panne/
  // Disponible sans naviguer vers la fiche équipement.
  // Si le nouveau statut résout l'incident (Disponible/Occupé après une Panne),
  // l'alerte se ferme automatiquement côté backend (auto_resolve_alerts_for_object).
  const changeObjetStatutFromAlert = async (id_objet, nouveauStatut, e) => {
    e?.stopPropagation();
    if (!id_objet || !nouveauStatut) return;
    if (!window.confirm(`Changer le statut de l'objet vers « ${nouveauStatut} » ?`)) return;

    // Update optimiste : si le nouveau statut est SAIN (Disponible/Occupé),
    // le backend va auto-résoudre toutes les alertes ouvertes de cet objet.
    // On reflète immédiatement ce résultat dans la liste pour que l'UI
    // réponde instantanément, sans attendre la fin du round-trip réseau.
    const willResolveAlerts = ['Disponible', 'Occupé'].includes(nouveauStatut);
    let snapshotAlertes = null;
    if (willResolveAlerts) {
      setAlertes((prev) => {
        snapshotAlertes = prev;
        const now = new Date().toISOString();
        return prev.map((a) => {
          if (a.id_objet !== id_objet) return a;
          if (a.est_resolu || a.status === 'resolved') return a;
          return { ...a, est_resolu: true, status: 'resolved', resolved_at: now, vu: true };
        });
      });
    }

    try {
      await api.put(`/objets/${id_objet}`, { statut: nouveauStatut });
      // Le PUT déclenche publish_status_change + publish_alert_event(resolved)
      // → le WS rafraîchit la liste. fetchAlertes pour bénéficier du
      // resolved_at server-side et auto-marquer comme lu.
      fetchAlertes(true);
    } catch (err) {
      // Rollback de l'update optimiste si l'appel a échoué.
      if (snapshotAlertes) setAlertes(snapshotAlertes);
      const detail = err?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : t('admin.error'));
    }
  };

  // Le plan 2D (rendu, layout par étage, gestion du clic) est maintenant
  // délégué au composant partagé `FloorPlanMap` — même source que /carte.

  // ────────────────────────────────────────────────────────────────
  //  Import JSON pour pré-remplir le formulaire « Ajouter Objet »
  // ────────────────────────────────────────────────────────────────
  // État du retour visuel (succès / erreur) du dernier import.
  const [jsonImport, setJsonImport] = useState({ ok: false, msg: '' });

  // Champs autorisés dans le JSON. Tout autre clé déclenche une erreur.
  // - REQUIRED : doivent être présents et non-vides (mêmes que les `required`
  //   du formulaire, sauf `mac_adresse` qui peut être complété à la main)
  // - OPTIONAL : peuvent être absents
  // - IGNORED  : volontairement bloqués → l'admin doit cliquer sur le plan
  //              pour fixer la position. JAMAIS auto-remplis depuis le JSON.
  const JSON_REQUIRED = ['nom_marque', 'nom_model', 'type_objet'];
  const JSON_OPTIONAL = ['description', 'mac_adresse', 'ip_adress', 'fonctionnalites'];
  const JSON_FORBIDDEN = ['id_salle', 'pos_x', 'pos_y', 'photo', 'statut', 'id_objet'];
  const JSON_ALLOWED_KEYS = new Set([...JSON_REQUIRED, ...JSON_OPTIONAL]);

  const handleJsonImport = (file) => {
    setJsonImport({ ok: false, msg: '' });
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.json')) {
      setJsonImport({ ok: false, msg: "Format invalide : seuls les fichiers .json sont acceptés." });
      return;
    }
    const reader = new FileReader();
    reader.onload = (ev) => {
      let data;
      try {
        data = JSON.parse(ev.target.result);
      } catch (err) {
        setJsonImport({ ok: false, msg: `JSON invalide : ${err.message}` });
        return;
      }
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        setJsonImport({ ok: false, msg: "Le JSON doit être un objet, pas un tableau ou une valeur primitive." });
        return;
      }

      // 1) Détection de clés interdites : position / statut ne doivent pas
      //    être passés via JSON — explicit > implicit.
      const forbidden = Object.keys(data).filter(k => JSON_FORBIDDEN.includes(k));
      if (forbidden.length > 0) {
        setJsonImport({
          ok: false,
          msg: `Attribut(s) interdit(s) : ${forbidden.join(', ')}. La position se sélectionne sur le plan, pas dans le JSON.`,
        });
        return;
      }

      // 2) Détection de clés inconnues (pas dans le schéma Objet).
      const unknown = Object.keys(data).filter(k => !JSON_ALLOWED_KEYS.has(k));
      if (unknown.length > 0) {
        setJsonImport({
          ok: false,
          msg: `Invalid attribute(s) : ${unknown.join(', ')}. Champs acceptés : ${[...JSON_ALLOWED_KEYS].join(', ')}.`,
        });
        return;
      }

      // 3) Vérif des champs requis.
      const missing = JSON_REQUIRED.filter(k => {
        const v = data[k];
        return v === undefined || v === null || String(v).trim() === '';
      });
      if (missing.length > 0) {
        setJsonImport({
          ok: false,
          msg: `Champ(s) requis manquant(s) : ${missing.join(', ')}.`,
        });
        return;
      }

      // 4) Validation type des fonctionnalités si fournies.
      let foncs = formData.fonctionnalites;
      if (data.fonctionnalites !== undefined) {
        if (!Array.isArray(data.fonctionnalites)) {
          setJsonImport({
            ok: false,
            msg: "Le champ « fonctionnalites » doit être un tableau (ex. [\"Wifi\", \"Scanner\"]).",
          });
          return;
        }
        foncs = data.fonctionnalites.map(f => String(f).trim()).filter(Boolean);
      }

      // 5) Tout est OK → on pré-remplit le formulaire SANS toucher à la
      //    position (id_salle / pos_x / pos_y restent intacts → l'admin
      //    DOIT cliquer sur le plan).
      setFormData(prev => ({
        ...prev,
        nom_marque:  String(data.nom_marque  ?? prev.nom_marque),
        nom_model:   String(data.nom_model   ?? prev.nom_model),
        type_objet:  String(data.type_objet  ?? prev.type_objet),
        description: data.description !== undefined ? String(data.description) : prev.description,
        mac_adresse: data.mac_adresse !== undefined ? String(data.mac_adresse) : prev.mac_adresse,
        ip_adress:   data.ip_adress   !== undefined ? String(data.ip_adress)   : prev.ip_adress,
        fonctionnalites: foncs,
        // id_salle / pos_x / pos_y volontairement non touchés.
      }));

      setJsonImport({
        ok: true,
        msg: `Formulaire pré-rempli depuis « ${file.name} ». Cliquez maintenant sur le plan pour placer l'objet.`,
      });
    };
    reader.onerror = () => {
      setJsonImport({ ok: false, msg: "Lecture du fichier impossible." });
    };
    reader.readAsText(file);
  };

  const handleAddSubmit = async (e) => {
    e.preventDefault();

    // Normalisation MAC : 48 bits = 6 octets, format xx:xx:xx:xx:xx:xx (lowercase).
    // On accepte les séparateurs :, -, . et l'absence de séparateur puis on reformate.
    const macRaw = (formData.mac_adresse || '').trim().toLowerCase();
    const macHex = macRaw.replace(/[^0-9a-f]/g, '');
    if (macHex.length !== 12) {
      alert("Adresse MAC invalide : attendu 48 bits (6 octets), ex. 48:9b:e0:3e:dd:11");
      return;
    }
    const macNormalized = macHex.match(/.{2}/g).join(':');

    try {
      const fonctionnalitesList = Array.isArray(formData.fonctionnalites)
        ? formData.fonctionnalites.map(f => String(f).trim()).filter(f => f)
        : [];

      const payload = {
        nom_marque: formData.nom_marque, nom_model: formData.nom_model, type_objet: formData.type_objet,
        description: formData.description, mac_adresse: macNormalized, ip_adress: formData.ip_adress,
        id_salle: parseInt(formData.id_salle), pos_x: formData.pos_x, pos_y: formData.pos_y, fonctionnalites: fonctionnalitesList
      };

      const res = await api.post('/objets', payload);
      const newObj = res.data;

      if (formData.photo) {
        const photoData = new FormData();
        photoData.append('file', formData.photo);
        await api.post(`/objets/${newObj.id_objet}/upload-photo`, photoData, {
          headers: { 'Content-Type': 'multipart/form-data' }
        });
      }

      alert("Équipement ajouté avec succès !");
      setFormData({ nom_marque: '', nom_model: '', type_objet: '', description: '', mac_adresse: '', ip_adress: '', id_salle: '', pos_x: null, pos_y: null, photo: null, fonctionnalites: [] });
      setNewFonc('');
      navigate('/admin/dashboard');
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      let msg;
      if (Array.isArray(detail)) {
        msg = detail.map(d => `${(d.loc || []).join('.')} : ${d.msg}`).join('\n');
      } else if (typeof detail === 'string') {
        msg = detail;
      } else {
        msg = err?.message || 'Erreur inconnue';
      }
      const dupHint = /duplicate|unique|déjà|already/i.test(msg) || status === 409
        ? `\n\nIndice : l'adresse MAC ${macNormalized} existe déjà en base.`
        : '';
      alert(`Erreur lors de l'ajout (HTTP ${status || '?'}) :\n${msg}${dupHint}`);
      console.error('POST /objets failed:', err);
    }
  };

  // --- RENDUS ---
  return (
    <main className="page-pad">
      <div className="container">

        {/* === BARRE D'OUTILS (boutons contextuels) ===
             Affichée uniquement sur les vues qui ont au moins un bouton
             utile, sinon on n'aurait qu'une bande blanche vide. Le badge
             LIVE/OFFLINE a été retiré (la connexion WS reste active en
             arrière-plan, simplement non affichée). */}
        {['users', 'equipments'].includes(view) && (
        <div className="admin-toolbar" style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', background: 'var(--surface)', padding: '12px 20px', borderRadius: '16px', boxShadow: '0 4px 6px -1px rgba(0, 0, 0, 0.05)', border: '1px solid var(--border)', marginBottom: '24px', flexWrap: 'wrap', gap: '12px' }}>
          {view === 'equipments' && (
            <button
              onClick={() => navigate('/admin/add')}
              style={{ display: 'flex', alignItems: 'center', padding: '11px 22px', borderRadius: '12px', fontWeight: 'bold', border: 'none', cursor: 'pointer', transition: 'all 0.2s', background: '#16a34a', color: '#ffffff', boxShadow: '0 4px 10px rgba(22, 163, 74, 0.2)' }}
            >
              <i className="fa-solid fa-plus" style={{ marginRight: '8px' }}></i> Ajouter un équipement
            </button>
          )}
          {view === 'users' && (
            <>
              <button
                onClick={() => window.dispatchEvent(new CustomEvent('admin:users:create'))}
                style={{ display: 'flex', alignItems: 'center', padding: '11px 22px', borderRadius: '12px', fontWeight: 'bold', border: 'none', cursor: 'pointer', transition: 'all 0.2s', background: '#16a34a', color: '#ffffff', boxShadow: '0 4px 10px rgba(22, 163, 74, 0.2)' }}
              >
                <i className="fa-solid fa-user-plus" style={{ marginRight: '8px' }}></i> Créer un utilisateur
              </button>
              <button
                onClick={() => window.dispatchEvent(new CustomEvent('admin:users:upload'))}
                style={{ display: 'flex', alignItems: 'center', padding: '11px 22px', borderRadius: '12px', fontWeight: 'bold', border: 'none', cursor: 'pointer', transition: 'all 0.2s', background: '#2563eb', color: '#ffffff', boxShadow: '0 4px 10px rgba(37, 99, 235, 0.2)' }}
              >
                <i className="fa-solid fa-file-excel" style={{ marginRight: '8px' }}></i> Importer Fichier
              </button>
            </>
          )}

        </div>
        )}

        {/* === CONTENU VIEWS === */}
        {['dashboard', 'users', 'equipments', 'nodes', 'floor-attribution'].includes(view) && <AdminDashboard currentTab={view} onAddEquipementClick={() => navigate('/admin/add')} />}

        {view === 'alerts' && (
          <section className="card admin">
            <div style={{ display: 'flex', alignItems: 'center', gap: '15px', marginBottom: '20px' }}>
              <div>
                <h1 className="section-title" style={{ margin: 0 }}>Gestion des Alertes</h1>
                <p className="subtitle" style={{ margin: 0 }}>Suivi des pannes IoT et signalements utilisateur.</p>
              </div>
            </div>

            {/* Filtre d'affichage : actives / résolues / toutes — visuel uniquement,
                les alertes résolues sont conservées en BDD pour l'historique. */}
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 12, marginBottom: 4 }}>
              {[
                { key: 'active',   label: 'Actives',   count: alertes.filter(a => (a.status || (a.est_resolu ? 'resolved' : 'active')) === 'active').length },
                { key: 'resolved', label: 'Résolues',  count: alertes.filter(a => (a.status || (a.est_resolu ? 'resolved' : 'active')) === 'resolved').length },
                { key: 'all',      label: 'Toutes',    count: alertes.length },
              ].map(opt => {
                const isActive = alertFilter === opt.key;
                return (
                  <button
                    key={opt.key}
                    type="button"
                    onClick={() => setAlertFilter(opt.key)}
                    style={{
                      padding: '7px 14px', borderRadius: 999, border: '1px solid',
                      borderColor: isActive ? '#2563eb' : '#cbd5e1',
                      background: isActive ? '#2563eb' : 'white',
                      color: isActive ? 'white' : '#475569',
                      fontWeight: 600, fontSize: 13, cursor: 'pointer',
                      display: 'inline-flex', alignItems: 'center', gap: 8,
                    }}
                  >
                    {opt.label}
                    <span style={{
                      background: isActive ? 'rgba(255,255,255,0.25)' : '#f1f5f9',
                      color: isActive ? 'white' : '#475569',
                      borderRadius: 999, padding: '1px 8px', fontSize: 11, fontWeight: 700,
                    }}>{opt.count}</span>
                  </button>
                );
              })}
            </div>

            <div style={{ marginTop: '12px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
              {error && <div className="chip chip-busy">{error}</div>}

              {(() => {
                const visibles = alertes.filter(a => {
                  const s = a.status || (a.est_resolu ? 'resolved' : 'active');
                  if (alertFilter === 'all') return true;
                  return s === alertFilter;
                });
                if (visibles.length === 0 && !error) {
                  return (
                    <div className="alert-empty-state">
                      <i className="fa-solid fa-check-circle alert-empty-icon"></i>
                      <p className="alert-empty-text">
                        {alertFilter === 'active'   ? 'Aucune alerte active'
                         : alertFilter === 'resolved' ? 'Aucune alerte résolue'
                         : 'Aucune alerte enregistrée'}
                      </p>
                    </div>
                  );
                }
                return null;
              })()}

              {alertes
                .filter(a => {
                  const s = a.status || (a.est_resolu ? 'resolved' : 'active');
                  if (alertFilter === 'all') return true;
                  return s === alertFilter;
                })
                .sort((a, b) => new Date(b.date_alerte) - new Date(a.date_alerte))
                .map(a => {

                const isSelected = selectedAlertId === a.id_alerte;
                const dateStr = new Intl.DateTimeFormat(locale, {
                  dateStyle: 'short', timeStyle: 'short'
                }).format(new Date(a.date_alerte));
                const alertStatus = a.status || (a.est_resolu ? 'resolved' : 'active');
                const isResolved = alertStatus === 'resolved';
                return (
                  <div
                    key={a.id_alerte}
                    onClick={() => {
                      if (a.source === 'Orchestrator') navigate('/admin/floor-attribution');
                      else if (a.id_objet) navigate(`/equipment/${a.id_objet}`);
                      else if (a.source === 'SystemSignup') navigate('/admin/users');
                      else setSelectedAlertId(isSelected ? null : a.id_alerte);
                    }}

                    title={
                      a.source === 'Orchestrator' ? 'Cliquer pour modifier l\'attribution des étages' :
                      a.id_objet ? "Consulter l'équipement" : ''
                    }
                    className={`alert-row${isSelected ? ' is-selected' : ''}`}
                    style={{ cursor: (a.id_objet || a.source === 'Orchestrator') ? 'pointer' : 'default', opacity: isResolved ? 0.7 : 1 }}
                  >
                    <div className="alert-row-icon" style={{
                      background: a.source === 'SystemSignup' ? '#eff6ff' : a.source === 'Orchestrator' ? '#ecfeff' : undefined,
                      color:      a.source === 'SystemSignup' ? '#3b82f6' : a.source === 'Orchestrator' ? '#0891b2' : undefined,
                    }}>
                      <i className={`fa-solid ${
                        a.source === 'SystemSignup' ? 'fa-user-plus' :
                        a.source === 'Orchestrator' ? 'fa-network-wired' :
                        'fa-triangle-exclamation'
                      }`} style={{ fontSize: '18px' }}></i>
                    </div>

                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px', flexWrap: 'wrap' }}>
                        <span className="alert-row-title">{a.source === 'SystemSignup' ? 'Administration' : (a.nom_objet || 'Objet Inconnu')}</span>
                        <span className={`alert-niveau alert-niveau-${(a.niveau || 'info').toLowerCase()}`}>{a.niveau}</span>
                        {/* Badge de statut alerte — séparé du « niveau » (Critical/Warning)
                            qui décrit la gravité, pas l'état du traitement. */}
                        <span style={{
                          fontSize: 11, fontWeight: 700, padding: '2px 9px', borderRadius: 999,
                          textTransform: 'uppercase', letterSpacing: '0.04em',
                          background: isResolved ? 'rgba(34,197,94,0.12)' : 'rgba(239,68,68,0.12)',
                          color: isResolved ? '#15803d' : '#b91c1c',
                          border: `1px solid ${isResolved ? 'rgba(34,197,94,0.35)' : 'rgba(239,68,68,0.35)'}`,
                        }}>
                          <i className={`fa-solid ${isResolved ? 'fa-check-circle' : 'fa-circle-dot'}`} style={{ marginRight: 4 }} />
                          {isResolved ? 'Résolue' : 'Active'}
                        </span>
                      </div>

                      <div className="alert-row-message">
                        {a.message}
                      </div>
                      <div className="alert-row-meta">
                        <i className="fa-regular fa-clock" style={{ marginRight: '4px' }}></i>{dateStr} • {a.source}
                      </div>
                    </div>

                    {/* Bouton "Résoudre" — ouvre un menu de statuts. Visible
                        uniquement pour les alertes ACTIVES liées à un objet. */}
                    {a.id_objet && !isResolved && (
                      <div data-status-menu style={{ position: 'relative', flexShrink: 0 }}>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setOpenStatusMenuFor(openStatusMenuFor === a.id_alerte ? null : a.id_alerte);
                          }}
                          title="Traiter — choisir un nouveau statut pour l'objet"
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: 8,
                            padding: '8px 16px',
                            borderRadius: 10,
                            background: '#16a34a',
                            color: '#ffffff',
                            border: 'none',
                            cursor: 'pointer',
                            fontWeight: 700,
                            fontSize: 14,
                            boxShadow: '0 2px 6px rgba(22, 163, 74, 0.3)',
                            transition: 'background 0.15s, transform 0.1s',
                          }}
                          onMouseEnter={(e) => { e.currentTarget.style.background = '#15803d'; }}
                          onMouseLeave={(e) => { e.currentTarget.style.background = '#16a34a'; }}
                        >
                          <i className="fa-solid fa-check" />
                          Résoudre
                        </button>

                        {openStatusMenuFor === a.id_alerte && (
                          <div
                            data-status-menu
                            onClick={(e) => e.stopPropagation()}
                            style={{
                              position: 'absolute',
                              top: 'calc(100% + 8px)',
                              right: 0,
                              minWidth: 180,
                              background: 'white',
                              border: '1px solid #e5e7eb',
                              borderRadius: 12,
                              boxShadow: '0 12px 24px -8px rgba(15, 23, 42, 0.18)',
                              overflow: 'hidden',
                              zIndex: 50,
                            }}
                          >
                            <div style={{ padding: '8px 12px', fontSize: 11, color: '#94a3b8', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', borderBottom: '1px solid #f1f5f9' }}>
                              Nouveau statut
                            </div>
                            {[
                              { v: 'Disponible',  c: '#16a34a', icon: 'fa-circle-check' },
                              { v: 'Occupé',      c: '#f59e0b', icon: 'fa-lock' },
                              { v: 'Quarantaine', c: '#7c3aed', icon: 'fa-shield-halved' },
                              { v: 'Panne',       c: '#ef4444', icon: 'fa-triangle-exclamation' },
                            ].map(({ v, c, icon }) => (
                              <button
                                key={v}
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setOpenStatusMenuFor(null);
                                  changeObjetStatutFromAlert(a.id_objet, v, e);
                                }}
                                style={{
                                  display: 'flex',
                                  alignItems: 'center',
                                  gap: 10,
                                  width: '100%',
                                  padding: '10px 14px',
                                  border: 'none',
                                  background: 'transparent',
                                  textAlign: 'left',
                                  cursor: 'pointer',
                                  fontSize: 14,
                                  color: '#1f2937',
                                  fontWeight: 600,
                                  transition: 'background 0.12s',
                                }}
                                onMouseEnter={(e) => { e.currentTarget.style.background = '#f8fafc'; }}
                                onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; }}
                              >
                                <i className={`fa-solid ${icon}`} style={{ color: c, width: 16 }} />
                                {v}
                              </button>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    <button
                      onClick={(e) => deleteAlerte(a.id_alerte, e)}
                      title="Supprimer l'alerte"
                      style={{
                        width: '32px',
                        height: '32px',
                        borderRadius: '50%',
                        background: '#dc2626',
                        color: 'white',
                        border: 'none',
                        cursor: 'pointer',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        fontSize: '13px',
                        flexShrink: 0,
                      }}
                    >
                      <i className="fa-solid fa-xmark"></i>
                    </button>
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {view === 'add' && (
          <section className="card admin">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '15px', marginBottom: '30px', flexWrap: 'wrap' }}>
              <div>
                <h1 className="section-title" style={{ margin: 0 }}>Ajouter un équipement</h1>
                <p className="subtitle" style={{ margin: 0 }}>Renseignez les détails et placez l'objet sur le plan interactif.</p>
              </div>
              {/* Bouton « Importer fichier JSON » — pré-remplit le formulaire
                  sans toucher à la position (que l'admin doit toujours cliquer
                  sur le plan). N'altère pas le flux manuel : le bouton est
                  optionnel. */}
              <label
                htmlFor="add-objet-json-input"
                title="Pré-remplit le formulaire à partir d'un fichier JSON. La position reste à choisir sur le plan."
                style={{
                  display: 'inline-flex', alignItems: 'center', gap: 8,
                  padding: '11px 18px', borderRadius: 12,
                  background: '#2563eb', color: 'white',
                  fontWeight: 700, fontSize: 14, cursor: 'pointer',
                  boxShadow: '0 4px 10px rgba(37, 99, 235, 0.25)',
                }}
              >
                <i className="fa-solid fa-file-code" />
                Importer fichier JSON
              </label>
              <input
                id="add-objet-json-input"
                type="file"
                accept=".json,application/json"
                style={{ display: 'none' }}
                onChange={(e) => {
                  handleJsonImport(e.target.files?.[0]);
                  // reset pour permettre de re-uploader le même fichier
                  e.target.value = '';
                }}
              />
            </div>

            {/* Feedback du dernier import : succès vert / erreur rouge */}
            {jsonImport.msg && (
              <div style={{
                padding: '10px 14px', borderRadius: 10, marginBottom: 16,
                background: jsonImport.ok ? '#dcfce7' : '#fee2e2',
                color:      jsonImport.ok ? '#166534' : '#991b1b',
                border: `1px solid ${jsonImport.ok ? '#bbf7d0' : '#fecaca'}`,
                fontSize: 14, display: 'flex', alignItems: 'flex-start', gap: 10,
              }}>
                <i className={`fa-solid ${jsonImport.ok ? 'fa-circle-check' : 'fa-circle-exclamation'}`} style={{ marginTop: 3 }} />
                <span style={{ flex: 1 }}>{jsonImport.msg}</span>
                <button
                  type="button"
                  onClick={() => setJsonImport({ ok: false, msg: '' })}
                  style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700 }}
                  aria-label="Fermer"
                >×</button>
              </div>
            )}

            <form onSubmit={handleAddSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: '15px' }}>
                <div>
                  <input required list="marques-list" placeholder="Marque (ex: HP, Cisco)" className="input" style={{ width: '100%' }} value={formData.nom_marque} onChange={e => setFormData({ ...formData, nom_marque: e.target.value })} />
                  <datalist id="marques-list">
                    {Array.from(new Set([...MARQUES_PAR_DEFAUT, ...marques])).map((m, idx) => <option key={idx} value={m} />)}
                  </datalist>
                </div>
                <input required type="text" placeholder="Modèle (ex: LaserJet 1020)" className="input" value={formData.nom_model} onChange={e => setFormData({ ...formData, nom_model: e.target.value })} />
                <div>
                  <input required list="types-list" placeholder="Type (ex: Imprimante, Routeur)" className="input" style={{ width: '100%' }} value={formData.type_objet} onChange={e => setFormData({ ...formData, type_objet: e.target.value })} />
                  <datalist id="types-list">
                    {Array.from(new Set([...TYPES_PAR_DEFAUT, ...types])).map((t, idx) => <option key={idx} value={t} />)}
                  </datalist>
                </div>
                <input required type="text" placeholder="Adresse MAC (Obligatoire)" className="input" value={formData.mac_adresse} onChange={e => setFormData({ ...formData, mac_adresse: e.target.value })} />
                <input type="text" placeholder="Adresse IP" className="input" value={formData.ip_adress} onChange={e => setFormData({ ...formData, ip_adress: e.target.value })} />
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <label style={{ fontSize: '0.85rem', color: '#6b7280', fontWeight: 'bold', marginLeft: '4px' }}>Fonctionnalités (cliquez pour sélectionner ; ajoutez-en de nouvelles si besoin)</label>
                  {fonctionnalitesDispo.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                      {fonctionnalitesDispo.map((f, idx) => {
                        const selected = formData.fonctionnalites.includes(f);
                        return (
                          <button
                            type="button"
                            key={idx}
                            onClick={() => setFormData({
                              ...formData,
                              fonctionnalites: selected
                                ? formData.fonctionnalites.filter(x => x !== f)
                                : [...formData.fonctionnalites, f]
                            })}
                            style={{
                              padding: '6px 12px', borderRadius: '999px', fontSize: '0.85rem',
                              border: selected ? '1px solid var(--primary)' : '1px solid #d1d5db',
                              background: selected ? 'var(--primary)' : 'white',
                              color: selected ? 'white' : '#374151',
                              cursor: 'pointer'
                            }}
                          >
                            {selected && <i className="fa-solid fa-check" style={{ marginRight: '6px' }} />}
                            {f}
                          </button>
                        );
                      })}
                    </div>
                  )}
                  {formData.fonctionnalites.filter(f => !fonctionnalitesDispo.includes(f)).length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                      {formData.fonctionnalites.filter(f => !fonctionnalitesDispo.includes(f)).map((f, idx) => (
                        <span key={`custom-${idx}`} style={{
                          padding: '6px 12px', borderRadius: '999px', fontSize: '0.85rem',
                          background: '#ecfccb', color: '#3f6212',
                          border: '1px solid #bef264', display: 'inline-flex', alignItems: 'center', gap: '6px'
                        }}>
                          {f}
                          <button
                            type="button"
                            onClick={() => setFormData({
                              ...formData,
                              fonctionnalites: formData.fonctionnalites.filter(x => x !== f)
                            })}
                            style={{ background: 'none', border: 'none', color: '#3f6212', cursor: 'pointer', padding: 0, fontSize: '0.9rem' }}
                            aria-label="Retirer"
                          >
                            <i className="fa-solid fa-xmark" />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                  <div style={{ display: 'flex', gap: '6px' }}>
                    <input
                      type="text"
                      placeholder="Ajouter une nouvelle fonctionnalité..."
                      className="input"
                      style={{ flex: 1 }}
                      value={newFonc}
                      onChange={e => setNewFonc(e.target.value)}
                      onKeyDown={e => {
                        if (e.key === 'Enter') {
                          e.preventDefault();
                          const v = newFonc.trim();
                          if (v && !formData.fonctionnalites.includes(v)) {
                            setFormData({ ...formData, fonctionnalites: [...formData.fonctionnalites, v] });
                          }
                          setNewFonc('');
                        }
                      }}
                    />
                    <button
                      type="button"
                      className="btn"
                      onClick={() => {
                        const v = newFonc.trim();
                        if (v && !formData.fonctionnalites.includes(v)) {
                          setFormData({ ...formData, fonctionnalites: [...formData.fonctionnalites, v] });
                        }
                        setNewFonc('');
                      }}
                    >
                      <i className="fa-solid fa-plus" /> Ajouter
                    </button>
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                  <label style={{ fontSize: '0.85rem', color: '#6b7280', fontWeight: 'bold', marginLeft: '4px' }}>Photo de l'objet (Optionnelle)</label>
                  <input type="file" accept="image/*" className="input" style={{ padding: '8px' }} onChange={e => setFormData({ ...formData, photo: e.target.files[0] })} />
                </div>
              </div>

              <textarea placeholder="Description optionnelle..." className="input" style={{ width: '100%', minHeight: '80px' }} value={formData.description} onChange={e => setFormData({ ...formData, description: e.target.value })} />

              <div>
                <h3 style={{ fontSize: '1.1rem', color: '#4b5563', marginBottom: '10px', borderBottom: '1px solid #e5e7eb', paddingBottom: '5px' }}>Localisation & Placement Interactif</h3>
                
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '15px', marginBottom: '15px' }}>
                  <div>
                    <label style={{ fontSize: '0.85rem', color: '#6b7280', fontWeight: 'bold' }}>Étage</label>
                    <select className="input" style={{ width: '100%' }} value={selectedEtage} onChange={e => {
                      setSelectedEtage(Number(e.target.value));
                      setFormData({ ...formData, id_salle: '', pos_x: null, pos_y: null });
                    }}>
                      {etages.map(et => <option key={et} value={et}>Étage {et}</option>)}
                    </select>
                  </div>

                </div>

                <div style={{ textAlign: 'center' }}>
                  <p style={{ fontSize: '0.95rem', color: '#6b7280', marginBottom: '12px' }}>Cliquez sur une salle du plan pour placer l'objet précisément :</p>
                  <div style={{ height: '420px', background: '#f8fafc', position: 'relative', border: '1px solid #e2e8f0', borderRadius: '8px', overflow: 'hidden' }}>
                    <FloorPlanMap
                      etage={selectedEtage}
                      salles={salles}
                      mode="place"
                      value={formData.id_salle ? { id_salle: Number(formData.id_salle), pos_x: formData.pos_x, pos_y: formData.pos_y } : null}
                      onChange={(pos) => setFormData({ ...formData, id_salle: pos.id_salle, pos_x: pos.pos_x, pos_y: pos.pos_y })}
                    />
                  </div>

                  {formData.pos_x !== null && formData.id_salle && (
                    <div style={{ marginTop: '15px', fontSize: '0.9rem', color: '#059669', fontWeight: 'bold', background: '#d1fae5', padding: '10px', borderRadius: '8px', display: 'inline-block' }}>
                      📍 Emplacement : {salles.find(s => String(s.id_salle) === String(formData.id_salle))?.nom_salle} ({Number(formData.pos_x).toFixed(1)}%, {Number(formData.pos_y).toFixed(1)}%)
                    </div>
                  )}
                </div>
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '15px', marginTop: '20px', borderTop: '1px solid #e5e7eb', paddingTop: '20px' }}>
                <button type="submit" className="btn" style={{ background: 'var(--primary)', color: 'white', padding: '15px 35px', fontSize: '1.1rem' }} disabled={!formData.id_salle || formData.pos_x === null}>
                  Enregistrer l'équipement final <i className="fa-solid fa-check" style={{ marginLeft: '8px' }}></i>
                </button>
              </div>
            </form>
          </section>
        )}

      </div>
    </main>
  );
};
export default Admin;
