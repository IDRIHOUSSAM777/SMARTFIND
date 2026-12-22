import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { PieChart, Pie, Cell, BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts';
import api from '../services/api';
import { useStatusContext } from '../contexts/StatusContext';
import EdgeStatusBanner from '../components/EdgeStatusBanner';
import AdminNodes from './AdminNodes';
import AdminFloorAttribution from './AdminFloorAttribution';

// ────────────────────────────────────────────────────────────────────────────
// Cartes statistiques (Disponible / Occupé / En panne / Quarantaine / Sécurité)
// ────────────────────────────────────────────────────────────────────────────
const STAT_CARDS = [
    { key: 'available_count',         label: 'Disponible',       icon: 'fa-check',                accent: '#10b981', bg: '#d1fae5', filterKey: 'dispo' },
    { key: 'occupied_count',          label: 'Occupé',           icon: 'fa-lock',                 accent: '#f59e0b', bg: '#fef3c7', filterKey: 'occup' },
    { key: 'broken_count',            label: 'En panne',         icon: 'fa-triangle-exclamation', accent: '#ef4444', bg: '#fee2e2', filterKey: 'panne' },
    { key: 'quarantine_count',        label: 'Quarantaine',      icon: 'fa-shield-halved',        accent: '#7c3aed', bg: '#ede9fe', filterKey: 'quarantaine' },
    { key: 'security_alerts_active',  label: 'Alerte sécurité',  icon: 'fa-user-secret',          accent: '#b91c1c', bg: '#fee2e2', filterKey: 'security' },
];

// ─── Top-10 d'utilisation : sélecteur de période ─────────────────────────────
// La liste des périodes vient du backend (GET /admin/stats/usage/periods).
// On ne montre que les mois qui ont effectivement des données archivées,
// plus le mois en cours. Les périodes "partielles" (tracking activé en cours
// de mois) sont étiquetées comme telles.
const PERIOD_CURRENT = 'current';

const formatPartialDate = (iso) => {
    if (!iso) return '';
    try {
        const d = new Date(iso);
        return d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' });
    } catch {
        return '';
    }
};

export default function AdminDashboard({ currentTab = 'dashboard' }) {
    const [stats, setStats] = useState(null);
    const [loading, setLoading] = useState(true);
    const [modal, setModal] = useState({ isOpen: false, title: '', data: [], kind: '' });
    const [selectedFloor, setSelectedFloor] = useState(null);
    const [usageTop, setUsageTop] = useState([]);
    const [usagePeriod, setUsagePeriod] = useState(PERIOD_CURRENT);
    const [usageLoading, setUsageLoading] = useState(false);
    const [usagePeriods, setUsagePeriods] = useState({ current: null, archived: [] });
    const [userModalOpen, setUserModalOpen] = useState(false);
    const [newUserForm, setNewUserForm] = useState({ nom: '', prenom: '', email: '' });
    const [userActionLoading, setUserActionLoading] = useState(false);

    // Import en masse via Excel — état dédié, n'interfère pas avec le formulaire manuel.
    const [uploadModalOpen, setUploadModalOpen] = useState(false);
    const [uploadFile, setUploadFile] = useState(null);
    const [uploadDragOver, setUploadDragOver] = useState(false);
    const [uploadResult, setUploadResult] = useState(null);
    const [uploadInProgress, setUploadInProgress] = useState(false);
    const [uploadError, setUploadError] = useState('');
    const navigate = useNavigate();
    const { getStatus, lastEvent } = useStatusContext();
    const [flashingIds, setFlashingIds] = useState(() => new Set());


    useEffect(() => {
        const handleOpenCreate = () => setUserModalOpen(true);
        window.addEventListener('admin:users:create', handleOpenCreate);
        return () => window.removeEventListener('admin:users:create', handleOpenCreate);
    }, []);

    // Ouverture du modal d'import Excel — découplé du formulaire manuel.
    useEffect(() => {
        const handleOpenUpload = () => {
            setUploadFile(null);
            setUploadResult(null);
            setUploadError('');
            setUploadModalOpen(true);
        };
        window.addEventListener('admin:users:upload', handleOpenUpload);
        return () => window.removeEventListener('admin:users:upload', handleOpenUpload);
    }, []);

    const handleUploadFilePick = (file) => {
        setUploadError('');
        setUploadResult(null);
        if (!file) return;
        if (!file.name.toLowerCase().endsWith('.xlsx')) {
            setUploadError('Seuls les fichiers .xlsx sont acceptés.');
            return;
        }
        setUploadFile(file);
    };

    const handleDownloadTemplate = async () => {
        try {
            const res = await api.get('/admin/users/template', { responseType: 'blob' });
            const url = window.URL.createObjectURL(new Blob([res.data]));
            const a = document.createElement('a');
            a.href = url;
            a.download = 'smartfind_users_template.xlsx';
            document.body.appendChild(a);
            a.click();
            a.remove();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            setUploadError(err.response?.data?.detail || 'Téléchargement du modèle impossible.');
        }
    };

    const handleUploadSubmit = async () => {
        if (!uploadFile || uploadInProgress) return;
        setUploadInProgress(true);
        setUploadError('');
        setUploadResult(null);
        try {
            const fd = new FormData();
            fd.append('file', uploadFile);
            const res = await api.post('/admin/users/upload', fd, {
                headers: { 'Content-Type': 'multipart/form-data' },
            });
            setUploadResult(res.data);
            // Rafraîchit la liste des comptes pour faire apparaître les nouveaux.
            fetchStats();
        } catch (err) {
            setUploadError(err.response?.data?.detail || 'Échec de l\'import.');
        } finally {
            setUploadInProgress(false);
        }
    };

    useEffect(() => {
        if (!lastEvent || lastEvent.id_objet == null) return;

        const id = lastEvent.id_objet;
        setFlashingIds((prev) => {
            const next = new Set(prev);
            next.add(id);
            return next;
        });
        const timer = setTimeout(() => {
            setFlashingIds((prev) => {
                if (!prev.has(id)) return prev;
                const next = new Set(prev);
                next.delete(id);
                return next;
            });
        }, 1500);
        return () => clearTimeout(timer);
    }, [lastEvent]);

    const openModal = (title, data, kind = '') => setModal({ isOpen: true, title, data, kind });
    const closeModal = () => setModal({ isOpen: false, title: '', data: [], kind: '' });

    useEffect(() => { fetchStats(); }, []);

    // Écoute les événements temps réel (objet/user/noeud/alert) et rafraîchit
    // le dashboard avec un debounce 400ms pour absorber les bursts.
    useEffect(() => {
        let timer = null;
        const refresh = () => {
            if (timer) clearTimeout(timer);
            timer = setTimeout(() => { fetchStats(); timer = null; }, 400);
        };
        window.addEventListener('admin:refresh:stats', refresh);
        window.addEventListener('admin:refresh:users', refresh);
        window.addEventListener('admin:refresh:objets', refresh);
        return () => {
            if (timer) clearTimeout(timer);
            window.removeEventListener('admin:refresh:stats', refresh);
            window.removeEventListener('admin:refresh:users', refresh);
            window.removeEventListener('admin:refresh:objets', refresh);
        };
    }, []);

    useEffect(() => {
        let cancelled = false;
        setUsageLoading(true);
        const url = usagePeriod === PERIOD_CURRENT
            ? '/admin/stats/usage/current?limit=10'
            : (() => {
                const [y, m] = usagePeriod.split('-');
                return `/admin/stats/usage/${parseInt(y, 10)}/${parseInt(m, 10)}?limit=10`;
            })();
        api.get(url)
            .then((res) => { if (!cancelled) setUsageTop(Array.isArray(res.data?.results) ? res.data.results : []); })
            .catch(() => { if (!cancelled) setUsageTop([]); })
            .finally(() => { if (!cancelled) setUsageLoading(false); });
        return () => { cancelled = true; };
    }, [usagePeriod]);

    useEffect(() => {
        let cancelled = false;
        api.get('/admin/stats/usage/periods')
            .then((res) => {
                if (cancelled) return;
                setUsagePeriods({
                    current: res.data?.current || null,
                    archived: Array.isArray(res.data?.archived) ? res.data.archived : [],
                });
            })
            .catch(() => {
                if (!cancelled) setUsagePeriods({ current: null, archived: [] });
            });
        return () => { cancelled = true; };
    }, []);

    const fetchStats = async () => {
        setLoading(true);
        try {
            const res = await api.get('/admin/dashboard-stats');
            setStats(res.data);
            
            // Si on est déjà sur l'onglet Utilisateurs et qu'il y a des nouveaux inscrits
            if (currentTab === 'users' && res.data.kpi.new_pending_count > 0) {
                api.post('/admin/users/mark-seen').catch(console.error);
            }
        } catch (error) {
            console.error('Erreur de récupération des analytiques :', error);
        } finally {
            setLoading(false);
        }
    };

    // Déclenchement du marquage comme vu lors du changement d'onglet vers 'users'
    useEffect(() => {
        if (currentTab === 'users' && stats?.kpi?.new_pending_count > 0) {
            api.post('/admin/users/mark-seen')
                .then(() => {
                    // Optionnel : mise à jour locale immédiate pour faire disparaître le badge
                    setStats(prev => ({
                        ...prev,
                        kpi: { ...prev.kpi, new_pending_count: 0 }
                    }));
                })
                .catch(console.error);
        }
    }, [currentTab]);

    const handleCreateUser = async (e) => {
        e.preventDefault();
        setUserActionLoading(true);
        try {
            await api.post('/admin/users', newUserForm);
            setUserModalOpen(false);
            setNewUserForm({ nom: '', prenom: '', email: '' });
            fetchStats();
        } catch (error) {
            alert(error.response?.data?.detail || "Erreur lors de la création de l'utilisateur");
        } finally {
            setUserActionLoading(false);
        }
    };

    const handleUserAction = async (id, action) => {
        setUserActionLoading(true);
        try {
            await api.put(`/admin/users/${id}/${action}`);
            // Mise à jour locale du statut pour éviter le flash du chargement global
            setStats(prev => {
                if (!prev) return prev;
                
                if (action === 'refuse') {
                    // Si c'est un refus, on supprime l'utilisateur de la liste locale
                    return {
                        ...prev,
                        details: {
                            ...prev.details,
                            users: prev.details.users.filter(u => u.id !== id)
                        }
                    };
                }

                const newStatus = action === 'approve' ? 'active' : 'disabled';
                return {
                    ...prev,
                    details: {
                        ...prev.details,
                        users: prev.details.users.map(u => 
                            u.id === id ? { ...u, status: newStatus } : u
                        )
                    }
                };
            });

        } catch (error) {
            alert(error.response?.data?.detail || "Erreur lors de l'opération");
        } finally {
            setUserActionLoading(false);
        }
    };



    const filterByStatutKey = (key) => {
        if (!stats) return [];
        return stats.details.equipments.filter((e) => String(e.statut || '').toLowerCase().includes(key));
    };

    const handleStatCardClick = (card) => {
        if (card.filterKey === 'security') {
            const data = (stats.security?.active_alerts || []).map((a) => ({
                id: a.id,
                marque: `Alerte #${a.id}`,
                modele: a.message,
                statut: a.niveau,
                mac: a.id_objet ? `Objet ${a.id_objet}` : '—',
                ip: a.date_alerte || '',
            }));
            openModal('Alertes Cybersécurité Actives', data, 'equipments');
            return;
        }
        openModal(`Équipements — ${card.label}`, filterByStatutKey(card.filterKey), 'equipments');
    };

    const CustomTooltip = ({ active, payload }) => {
        if (active && payload && payload.length) {
            const data = payload[0].payload;
            return (
                <div style={{ background: 'white', border: '1px solid #e5e7eb', padding: '12px 16px', borderRadius: 12, boxShadow: '0 10px 15px -3px rgba(0,0,0,0.1)' }}>
                    <p style={{ fontWeight: 700, color: '#1f2937', margin: '0 0 4px 0', fontSize: 15 }}>{data.salle}</p>
                    {data.etage !== '-' && <p style={{ fontSize: 13, color: '#6b7280', margin: '0 0 8px 0', fontWeight: 500 }}>Étage : {data.etage}</p>}
                    <p style={{ fontSize: 14, fontWeight: 700, color: '#3b82f6', margin: 0 }}>
                        {payload[0].value} équipement{payload[0].value !== 1 ? 's' : ''}
                    </p>
                </div>
            );
        }
        return null;
    };

    if (loading) {
        return (
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', height: 256, color: '#6b7280', fontWeight: 500 }}>
                <i className="fa-solid fa-spinner fa-spin" style={{ fontSize: 28, marginBottom: 16 }} />
                Chargement des données en direct…
            </div>
        );
    }

    if (!stats) {
        return <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: 256, color: '#ef4444', fontWeight: 500 }}>Erreur lors du chargement des analytiques.</div>;
    }

    const activeFloors = [...new Set(stats.charts.room_bars.map((r) => String(r.etage)))].filter((f) => f !== '-').map(Number);
    const maxFloor = activeFloors.length > 0 ? Math.max(...activeFloors) : 0;
    const floors = [];
    for (let i = 0; i <= maxFloor; i++) floors.push(i);
    const effectiveFloor = selectedFloor !== null ? selectedFloor : (floors.length > 0 ? floors[0] : 0);
    const filteredRoomBars = stats.charts.room_bars.filter((r) => String(r.etage) === String(effectiveFloor));

    // ─── Styles partagés ────────────────────────────────────────────────────
    const sectionCard = {
        background: 'white',
        borderRadius: 16,
        border: '1px solid #e5e7eb',
        padding: 24,
        boxShadow: '0 1px 2px rgba(15,23,42,0.04)',
    };

    const sidebarBtn = (active = false) => ({
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        width: '100%',
        padding: '12px 14px',
        borderRadius: 12,
        border: 'none',
        background: active ? '#eff6ff' : 'transparent',
        color: active ? '#1d4ed8' : '#475569',
        fontWeight: 600,
        fontSize: 14,
        cursor: 'pointer',
        textAlign: 'left',
        transition: 'background 0.15s, color 0.15s',
    });

    return (
        <>
        <div style={{
            display: 'grid',
            gridTemplateColumns: '240px 1fr',
            background: '#f8fafc',
            border: '1px solid #e5e7eb',
            borderRadius: 16,
            overflow: 'hidden',
            minHeight: 'calc(100vh - 200px)',
            alignItems: 'stretch',
        }}>

            {/* ═══════════════════════════ SIDEBAR ═══════════════════════════ */}
            <aside style={{
                background: '#ffffff',
                borderRight: '1px solid #e5e7eb',
                boxShadow: '1px 0 2px 0 rgba(0, 0, 0, 0.05)',
                padding: '24px 16px',
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
            }}>
                <div style={{ padding: '4px 12px 16px 12px' }}>
                    <h3 style={{ margin: 0, fontSize: 11, letterSpacing: '0.1em', color: '#94a3b8', fontWeight: 700, textTransform: 'uppercase' }}>
                        Administration
                    </h3>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <button
                        type="button"
                        style={sidebarBtn(currentTab === 'dashboard')}
                        onClick={() => navigate('/admin/dashboard')}
                    >
                        <i className="fa-solid fa-shield-halved" style={{ fontSize: 16, width: 20 }} />
                        <span>Tableau de bord</span>
                    </button>

                    <button
                        type="button"
                        style={{ ...sidebarBtn(currentTab === 'users'), position: 'relative' }}
                        onClick={() => navigate('/admin/users')}
                    >
                        <i className="fa-solid fa-users" style={{ fontSize: 16, width: 20 }} />
                        <span>Utilisateurs</span>
                        {stats.kpi.new_pending_count > 0 && (
                            // Pastille rouge avec le nombre de demandes en attente
                            // non encore vues. Disparaît automatiquement quand
                            // l'admin ouvre l'onglet : useEffect plus haut envoie
                            // POST /admin/users/mark-seen → vu_par_admin=True.
                            <span
                                title={`${stats.kpi.new_pending_count} demande(s) d'inscription en attente`}
                                style={{
                                    position: 'absolute',
                                    top: 8,
                                    right: 10,
                                    minWidth: 20,
                                    height: 20,
                                    padding: '0 6px',
                                    borderRadius: 999,
                                    background: '#ef4444',
                                    color: 'white',
                                    fontSize: 11,
                                    fontWeight: 800,
                                    display: 'inline-flex',
                                    alignItems: 'center',
                                    justifyContent: 'center',
                                    border: '2px solid white',
                                    boxShadow: '0 2px 6px rgba(239,68,68,0.45)',
                                    lineHeight: 1,
                                    animation: 'admin-badge-pulse 1.6s ease-in-out infinite',
                                }}
                            >
                                {stats.kpi.new_pending_count > 99 ? '99+' : stats.kpi.new_pending_count}
                            </span>
                        )}
                    </button>

                    <button
                        type="button"
                        style={sidebarBtn(currentTab === 'equipments')}
                        onClick={() => navigate('/admin/equipments')}
                    >
                        <i className="fa-solid fa-boxes-stacked" style={{ fontSize: 16, width: 20 }} />
                        <span>Équipements</span>
                    </button>

                    <button
                        type="button"
                        style={sidebarBtn(currentTab === 'nodes' || currentTab === 'floor-attribution')}
                        onClick={() => navigate('/admin/nodes')}
                    >
                        <i className="fa-solid fa-network-wired" style={{ fontSize: 16, width: 20 }} />
                        <span>Nœuds</span>
                    </button>
                </div>
            </aside>

            {/* ═══════════════════════════ MAIN ═══════════════════════════ */}
            <main style={{ display: 'flex', flexDirection: 'column', gap: 24, minWidth: 0, padding: 24, background: '#f8fafc' }}>

                {currentTab === 'nodes' && <AdminNodes />}
                {currentTab === 'floor-attribution' && <AdminFloorAttribution />}

                {currentTab === 'users' && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
                        {/* ─── USER SUMMARY STATS (KPIs) ───────────────── */}
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 16 }}>
                            <div style={{...sectionCard, padding: '16px 20px', display: 'flex', alignItems: 'center', gap: 16, borderLeft: '4px solid #3b82f6'}}>
                                <div style={{ width: 40, height: 40, borderRadius: 10, background: '#eff6ff', color: '#3b82f6', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
                                    <i className="fa-solid fa-users" />
                                </div>
                                <div>
                                    <p style={{ margin: 0, fontSize: 11, fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>Total</p>
                                    <p style={{ margin: 0, fontSize: 20, fontWeight: 800, color: '#1e293b' }}>{stats.details.users.length}</p>
                                </div>
                            </div>
                            <div style={{...sectionCard, padding: '16px 20px', display: 'flex', alignItems: 'center', gap: 16, borderLeft: '4px solid #10b981'}}>
                                <div style={{ width: 40, height: 40, borderRadius: 10, background: '#dcfce7', color: '#10b981', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
                                    <i className="fa-solid fa-user-check" />
                                </div>
                                <div>
                                    <p style={{ margin: 0, fontSize: 11, fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>Actifs</p>
                                    <p style={{ margin: 0, fontSize: 20, fontWeight: 800, color: '#1e293b' }}>{stats.details.users.filter(u => u.status === 'active' || u.status === 'approved').length}</p>
                                </div>
                            </div>
                            <div style={{...sectionCard, padding: '16px 20px', display: 'flex', alignItems: 'center', gap: 16, borderLeft: '4px solid #f59e0b'}}>
                                <div style={{ width: 40, height: 40, borderRadius: 10, background: '#fef3c7', color: '#f59e0b', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
                                    <i className="fa-solid fa-user-clock" />
                                </div>
                                <div>
                                    <p style={{ margin: 0, fontSize: 11, fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>En attente</p>
                                    <p style={{ margin: 0, fontSize: 20, fontWeight: 800, color: '#1e293b' }}>{stats.details.users.filter(u => u.status === 'pending').length}</p>
                                </div>
                            </div>
                            <div style={{...sectionCard, padding: '16px 20px', display: 'flex', alignItems: 'center', gap: 16, borderLeft: '4px solid #ef4444'}}>
                                <div style={{ width: 40, height: 40, borderRadius: 10, background: '#fee2e2', color: '#ef4444', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
                                    <i className="fa-solid fa-user-slash" />
                                </div>
                                <div>
                                    <p style={{ margin: 0, fontSize: 11, fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>Désactivés</p>
                                    <p style={{ margin: 0, fontSize: 20, fontWeight: 800, color: '#1e293b' }}>{stats.details.users.filter(u => u.status === 'disabled').length}</p>

                                </div>
                            </div>
                        </div>

                        {/* ─── PENDING USERS ───────────────────────── */}
                        {stats.details.users.filter(u => u.status === 'pending').length > 0 && (
                            <section style={{...sectionCard, borderLeft: '4px solid #f59e0b', padding: '20px 24px'}}>
                                <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 20 }}>
                                    <div style={{ width: 8, height: 8, borderRadius: '50%', background: '#f59e0b', boxShadow: '0 0 0 4px rgba(245, 158, 11, 0.2)' }} />
                                    <h3 style={{ fontSize: 16, fontWeight: 700, color: '#92400e', margin: 0 }}>
                                        Demandes d'inscription en attente
                                    </h3>
                                </div>
                                <div style={{ overflowX: 'auto' }}>
                                    <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
                                        <thead>
                                            <tr style={{ color: '#64748b', fontSize: 11, textTransform: 'uppercase', letterSpacing: '0.05em', borderBottom: '2px solid #f1f5f9' }}>
                                                <th style={{ padding: '0 12px 12px 12px' }}>Candidat</th>
                                                <th style={{ padding: '0 12px 12px 12px' }}>Email</th>
                                                <th style={{ padding: '0 12px 12px 12px', textAlign: 'right' }}>Décision</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {stats.details.users.filter(u => u.status === 'pending').map((item, i) => (
                                                <tr key={i} style={{ borderBottom: '1px solid #f1f5f9' }}>
                                                    <td style={{ padding: '16px 12px', fontWeight: 600, color: '#0f172a' }}>{item.nom} {item.prenom}</td>
                                                    <td style={{ padding: '16px 12px', color: '#475569', fontSize: 13 }}>{item.email}</td>
                                                    <td style={{ padding: '16px 12px', textAlign: 'right' }}>
                                                        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                                                            <button 
                                                                onClick={() => handleUserAction(item.id, 'approve')}
                                                                disabled={userActionLoading}
                                                                style={{ padding: '6px 14px', background: '#10b981', color: '#ffffff', border: 'none', borderRadius: '8px', fontSize: 13, fontWeight: 700, cursor: 'pointer', transition: 'all 0.2s' }}
                                                            >
                                                                Approuver
                                                            </button>
                                                            <button 
                                                                onClick={() => handleUserAction(item.id, 'refuse')}
                                                                disabled={userActionLoading}
                                                                style={{ padding: '6px 14px', background: '#fef2f2', color: '#ef4444', border: '1px solid #fee2e2', borderRadius: '8px', fontSize: 13, fontWeight: 700, cursor: 'pointer', transition: 'all 0.2s' }}
                                                            >
                                                                Refuser
                                                            </button>
                                                        </div>
                                                    </td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            </section>
                        )}

                        {/* ─── ACTIVE USERS ───────────────────────── */}
                        <section style={{...sectionCard, padding: '24px'}}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '24px' }}>
                                <h3 style={{ fontSize: 18, fontWeight: 700, color: '#1e293b', margin: 0 }}>
                                    Gestion des Comptes
                                </h3>
                                <div style={{ fontSize: 12, color: '#64748b', fontWeight: 500, background: '#f8fafc', padding: '4px 12px', borderRadius: 20, border: '1px solid #e2e8f0' }}>
                                    {stats.details.users.filter(u => u.status !== 'pending' && u.status !== 'refused').length} comptes répertoriés
                                </div>
                            </div>


                            <div style={{ overflowX: 'auto' }}>
                                <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
                                    <thead>
                                        <tr style={{ color: '#64748b', fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.05em', borderBottom: '2px solid #e2e8f0' }}>
                                            <th style={{ padding: '0 12px 12px 12px' }}>Nom Complet</th>
                                            <th style={{ padding: '0 12px 12px 12px' }}>Email</th>
                                            <th style={{ padding: '0 12px 12px 12px' }}>Statut</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {stats.details.users
                                            .filter(u => u.status !== 'pending' && u.status !== 'refused')
                                            .sort((a, b) => {
                                                // Sort active first, then disabled
                                                if (a.status === 'active' && b.status !== 'active') return -1;
                                                if (a.status !== 'active' && b.status === 'active') return 1;
                                                return 0;
                                            })
                                            .map((item, i) => (
                                                <tr key={i} style={{ borderBottom: '1px solid #f1f5f9', opacity: item.status === 'disabled' ? 0.7 : 1 }}>
                                                    <td style={{ padding: '16px 12px', fontWeight: 600, color: item.status === 'disabled' ? '#64748b' : '#0f172a' }}>
                                                        {item.nom} {item.prenom} 
                                                    </td>

                                                    <td style={{ padding: '16px 12px', color: '#475569' }}>{item.email}</td>
                                                    <td style={{ padding: '16px 12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                                                        <span style={{ 
                                                            padding: '4px 8px', borderRadius: '999px', fontSize: '12px', fontWeight: '600', 
                                                            background: (item.status === 'active' || item.status === 'approved') ? '#dcfce7' : '#fee2e2', 
                                                            color: (item.status === 'active' || item.status === 'approved') ? '#166534' : '#991b1b' 
                                                        }}>
                                                            {item.status.toUpperCase()}
                                                        </span>
                                                        {(item.status === 'active' || item.status === 'approved') && item.email !== 'admin@smartfind.com' && (
                                                            <button 
                                                                onClick={() => handleUserAction(item.id, 'disable')}
                                                                disabled={userActionLoading}
                                                                style={{ padding: '4px 8px', background: 'transparent', color: '#ef4444', border: '1px solid #ef4444', borderRadius: '6px', fontSize: '11px', fontWeight: 'bold', cursor: 'pointer' }}
                                                            >
                                                                Désactiver
                                                            </button>
                                                        )}
                                                        {item.status === 'disabled' && (
                                                            <button 
                                                                onClick={() => handleUserAction(item.id, 'approve')}
                                                                disabled={userActionLoading}
                                                                style={{ padding: '4px 8px', background: 'transparent', color: '#10b981', border: '1px solid #10b981', borderRadius: '6px', fontSize: '11px', fontWeight: 'bold', cursor: 'pointer' }}
                                                            >
                                                                Réactiver
                                                            </button>
                                                        )}
                                                    </td>
                                                </tr>
                                            ))}

                                    </tbody>
                                </table>
                            </div>
                        </section>
                    </div>
                )}


                {currentTab === 'equipments' && (
                    <section style={sectionCard}>
                        <h3 style={{ fontSize: 18, fontWeight: 700, color: '#111827', margin: '0 0 20px 0' }}>Tous les Équipements ({stats.details.equipments.length})</h3>
                        <div style={{ overflowX: 'auto' }}>
                            <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
                                <thead>
                                    <tr style={{ color: '#64748b', fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.05em', borderBottom: '2px solid #e2e8f0' }}>
                                        <th style={{ padding: '0 12px 12px 12px' }}>Marque & Modèle</th>
                                        <th style={{ padding: '0 12px 12px 12px' }}>Adresses Réseau</th>
                                        <th style={{ padding: '0 12px 12px 12px' }}>Statut</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {stats.details.equipments.map((item, i) => {
                                        const liveStatut = getStatus(item.id) ?? item.statut;
                                        return (
                                            <tr key={i} style={{ borderBottom: '1px solid #f1f5f9', cursor: 'pointer', transition: 'background 0.15s' }}
                                                onClick={() => navigate(`/equipment/${item.id}`)}
                                                onMouseEnter={(e) => { e.currentTarget.style.background = '#f8fafc'; }}
                                                onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; }}>
                                                <td style={{ padding: '16px 12px', fontWeight: 600, color: '#0f172a' }}>
                                                    {item.marque} <span style={{ color: '#64748b', fontWeight: 400 }}>{item.modele}</span>
                                                </td>
                                                <td style={{ padding: '16px 12px', color: '#475569', fontSize: 13, fontFamily: 'monospace' }}>
                                                    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                                                        <span><i className="fa-solid fa-microchip" style={{ width: 16, color: '#94a3b8' }} /> {item.mac || 'N/A'}</span>
                                                        {item.ip && <span><i className="fa-solid fa-network-wired" style={{ width: 16, color: '#94a3b8' }} /> {item.ip}</span>}
                                                    </div>
                                                </td>
                                                <td style={{ padding: '16px 12px' }}>
                                                    <span style={{
                                                        padding: '6px 12px', borderRadius: 999, fontSize: 12, fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: 6,
                                                        background: String(liveStatut).toLowerCase().includes('dispo') ? '#dcfce7' : String(liveStatut).toLowerCase().includes('occup') ? '#fef3c7' : '#fee2e2',
                                                        color: String(liveStatut).toLowerCase().includes('dispo') ? '#166534' : String(liveStatut).toLowerCase().includes('occup') ? '#92400e' : '#991b1b',
                                                    }}>
                                                        <span style={{ width: 6, height: 6, borderRadius: '50%',
                                                            background: String(liveStatut).toLowerCase().includes('dispo') ? '#22c55e' : String(liveStatut).toLowerCase().includes('occup') ? '#f59e0b' : '#ef4444' }} />
                                                        {liveStatut}
                                                    </span>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </section>
                )}

                {currentTab === 'dashboard' && (
                    <>

                {/* ─── Bannière Edge Computing (PART 2 brief) ─────────────── */}
                <EdgeStatusBanner />

                {/* ─── KPI Cards (5 statuts) ──────────────────────────────── */}
                <section style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 16 }}>
                    {STAT_CARDS.map((card) => (
                        <button
                            key={card.key}
                            type="button"
                            onClick={() => handleStatCardClick(card)}
                            style={{
                                ...sectionCard,
                                padding: 20,
                                cursor: 'pointer',
                                borderLeft: `4px solid ${card.accent}`,
                                display: 'flex',
                                alignItems: 'center',
                                justifyContent: 'space-between',
                                transition: 'transform 0.15s, box-shadow 0.15s',
                                textAlign: 'left',
                            }}
                            onMouseEnter={(e) => { e.currentTarget.style.transform = 'translateY(-2px)'; e.currentTarget.style.boxShadow = '0 8px 16px -4px rgba(15,23,42,0.08)'; }}
                            onMouseLeave={(e) => { e.currentTarget.style.transform = 'translateY(0)'; e.currentTarget.style.boxShadow = '0 1px 2px rgba(15,23,42,0.04)'; }}
                        >
                            <div>
                                <p style={{ fontSize: 11, color: card.accent, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', margin: 0 }}>{card.label}</p>
                                <p style={{ fontSize: 28, fontWeight: 800, color: '#1f2937', margin: '4px 0 0 0' }}>{stats.kpi[card.key] ?? 0}</p>
                            </div>
                            <div style={{ width: 44, height: 44, borderRadius: '50%', background: card.bg, color: card.accent, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
                                <i className={`fa-solid ${card.icon}`} />
                            </div>
                        </button>
                    ))}
                </section>

                {/* ─── 1. Répartition globale ──────────────────────────────── */}
                {(() => {
                    const pieTotal = stats.charts.status_pie.reduce((sum, s) => sum + (s.value || 0), 0);
                    return (
                        <section style={sectionCard}>
                            <h3 style={{ fontSize: 18, fontWeight: 700, color: '#111827', margin: '0 0 24px 0' }}>Répartition globale</h3>

                            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 24, alignItems: 'center' }}>
                                {/* Donut à gauche */}
                                <div style={{ height: 280 }}>
                                    <ResponsiveContainer width="100%" height="100%">
                                        <PieChart>
                                            <Pie
                                                data={stats.charts.status_pie}
                                                cx="50%"
                                                cy="50%"
                                                innerRadius={70}
                                                outerRadius={110}
                                                paddingAngle={2}
                                                dataKey="value"
                                                stroke="#ffffff"
                                                strokeWidth={2}
                                                label={({ percent }) => percent > 0 ? `${(percent * 100).toFixed(1)}%` : ''}
                                            >
                                                {stats.charts.status_pie.map((entry, index) => (
                                                    <Cell key={`cell-${index}`} fill={entry.color} />
                                                ))}
                                            </Pie>
                                            <Tooltip
                                                formatter={(value, name) => [
                                                    `${value} (${pieTotal > 0 ? ((value / pieTotal) * 100).toFixed(1) : 0}%)`,
                                                    name,
                                                ]}
                                                contentStyle={{ borderRadius: 12, border: 'none', boxShadow: '0 10px 15px -3px rgba(0,0,0,0.1)' }}
                                            />
                                        </PieChart>
                                    </ResponsiveContainer>
                                </div>

                                {/* Légende à droite : nom + count (pct%) */}
                                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                                    {stats.charts.status_pie.map((s, i) => {
                                        const pct = pieTotal > 0 ? (s.value / pieTotal) * 100 : 0;
                                        return (
                                            <div key={i} style={{ display: 'grid', gridTemplateColumns: '14px 1fr auto', alignItems: 'center', gap: 12, fontSize: 14 }}>
                                                <span style={{ width: 10, height: 10, borderRadius: '50%', backgroundColor: s.color }} />
                                                <span style={{ color: '#475569', fontWeight: 500 }}>{s.name}</span>
                                                <span style={{ color: '#1f2937', fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>
                                                    {s.value} <span style={{ color: '#94a3b8', fontWeight: 500 }}>({pct.toFixed(1)}%)</span>
                                                </span>
                                            </div>
                                        );
                                    })}
                                </div>
                            </div>
                        </section>
                    );
                })()}

                {/* ─── 2. Équipements par salle ────────────────────────────── */}
                <section style={sectionCard}>
                    <header style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 24, flexWrap: 'wrap', gap: 12 }}>
                        <div>
                            <h3 style={{ fontSize: 18, fontWeight: 700, color: '#111827', margin: 0 }}>2. Équipements par salle</h3>
                            <p style={{ fontSize: 13, color: '#64748b', margin: '4px 0 0 0' }}>Densité des objets par zone géographique</p>
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10, background: '#f8fafc', padding: '4px 12px', borderRadius: 10, border: '1px solid #e2e8f0' }}>
                            <label style={{ fontSize: 12, color: '#64748b', fontWeight: 700, textTransform: 'uppercase' }}>Étage</label>
                            <select
                                value={effectiveFloor}
                                onChange={(e) => setSelectedFloor(e.target.value)}
                                style={{
                                    padding: '6px 4px',
                                    border: 'none',
                                    background: 'transparent',
                                    color: '#1f2937',
                                    fontWeight: 700,
                                    fontSize: 14,
                                    outline: 'none',
                                    cursor: 'pointer',
                                }}
                            >
                                {floors.map((f) => <option key={f} value={f}>{f}</option>)}
                            </select>
                        </div>
                    </header>
                    <div style={{ height: 320, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                        {filteredRoomBars.length > 0 ? (
                            <ResponsiveContainer width="100%" height="100%">
                                <BarChart data={filteredRoomBars} margin={{ top: 10, right: 10, left: -20, bottom: 0 }}>
                                    <XAxis dataKey="salle" tick={{ fontSize: 12, fill: '#64748b' }} axisLine={false} tickLine={false} />
                                    <YAxis allowDecimals={false} tick={{ fontSize: 12, fill: '#64748b' }} axisLine={false} tickLine={false} />
                                    <Tooltip content={<CustomTooltip />} cursor={{ fill: '#f3f4f6' }} />
                                    <Bar dataKey="count" fill="#3b82f6" radius={[6, 6, 0, 0]} barSize={45} />
                                </BarChart>
                            </ResponsiveContainer>
                        ) : (
                            <p style={{ color: '#94a3b8', fontWeight: 500, fontSize: 14 }}>Aucun équipement dans cet étage.</p>
                        )}
                    </div>
                </section>

                {/* ─── 3. Les plus populaires ──────────────────────────────── */}
                <section style={{ ...sectionCard, padding: 0, overflow: 'hidden' }}>
                    <header style={{ padding: '20px 24px', borderBottom: '1px solid #f1f5f9', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                        <div>
                            <h3 style={{ fontSize: 18, fontWeight: 700, color: '#111827', margin: 0 }}>3. Les plus populaires</h3>
                            <p style={{ fontSize: 13, color: '#64748b', margin: '4px 0 0 0' }}>Top des objets les plus utilisés (favoris)</p>
                        </div>
                        <span style={{ background: '#fef3c7', color: '#92400e', fontSize: 12, fontWeight: 700, padding: '4px 12px', borderRadius: 999, border: '1px solid #fde68a' }}>TOP 10</span>
                    </header>
                    {stats.events.popular_items && stats.events.popular_items.length > 0 ? (
                        <ul style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                            {stats.events.popular_items.map((item, i) => (
                                <li
                                    key={i}
                                    onClick={() => navigate(`/equipment/${item.id}`)}
                                    style={{ padding: '16px 24px', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16, borderBottom: i === stats.events.popular_items.length - 1 ? 'none' : '1px solid #f3f4f6', cursor: 'pointer', transition: 'background 0.15s' }}
                                    onMouseEnter={(e) => { e.currentTarget.style.background = '#f8fafc'; }}
                                    onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; }}
                                >
                                    <div style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
                                        <div style={{ width: 40, height: 40, borderRadius: 10, background: '#fffbeb', color: '#f59e0b', display: 'flex', alignItems: 'center', justifyContent: 'center', fontWeight: 700, fontSize: 16 }}>
                                            {i + 1}
                                        </div>
                                        <div>
                                            <p style={{ fontSize: 15, fontWeight: 600, color: '#111827', margin: 0 }}>{item.marque} {item.modele}</p>
                                            <p style={{ fontSize: 12, color: '#6b7280', margin: 0 }}>
                                                {item.count} utilisateur{item.count > 1 ? 's ont' : ' a'} épinglé cet objet
                                            </p>
                                        </div>
                                    </div>
                                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, color: '#f59e0b', fontWeight: 700 }}>
                                        {item.count} <i className="fa-solid fa-star" />
                                    </div>
                                </li>
                            ))}
                        </ul>
                    ) : (
                        <div style={{ padding: 40, textAlign: 'center' }}>
                            <i className="fa-solid fa-star-half-stroke" style={{ fontSize: 36, color: '#e5e7eb', marginBottom: 12 }} />
                            <p style={{ fontSize: 15, fontWeight: 500, color: '#6b7280', margin: 0 }}>Aucun favori enregistré</p>
                        </div>
                    )}
                </section>

                {/* ─── 4. Top 10 objets les plus utilisés ──────────────────── */}
                {(() => {
                    // Sélection courante (current ou un mois archivé) — sert au sous-titre.
                    const selectedPeriod = usagePeriod === PERIOD_CURRENT
                        ? usagePeriods.current
                        : (usagePeriods.archived.find((p) => p.key === usagePeriod) || null);
                    return (
                <section style={sectionCard}>
                    <header style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16, flexWrap: 'wrap', gap: 12 }}>
                        <div>
                            <h3 style={{ fontSize: 18, fontWeight: 700, color: '#111827', margin: 0 }}>
                                <i className="fa-solid fa-fire" style={{ color: '#ef4444', marginRight: 8 }} />
                                Top 10 objets les plus utilisés
                            </h3>
                            <p style={{ fontSize: 13, color: '#64748b', margin: '4px 0 0 0' }}>
                                Compté à chaque transition vers « Occupé ». Réinitialisé chaque mois.
                                {selectedPeriod?.is_partial && selectedPeriod?.started_at && (
                                    <>
                                        {' '}
                                        <span style={{ color: '#b45309', fontWeight: 600 }}>
                                            Période partielle — données depuis le {formatPartialDate(selectedPeriod.started_at)}.
                                        </span>
                                    </>
                                )}
                            </p>
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                            <label style={{ fontSize: 13, color: '#64748b', fontWeight: 500 }}>Période :</label>
                            <select
                                value={usagePeriod}
                                onChange={(e) => setUsagePeriod(e.target.value)}
                                style={{
                                    padding: '6px 14px',
                                    borderRadius: 8,
                                    border: '1px solid #cbd5e1',
                                    background: 'white',
                                    color: '#1f2937',
                                    fontWeight: 600,
                                    fontSize: 14,
                                    outline: 'none',
                                    cursor: 'pointer',
                                }}
                            >
                                {usagePeriods.current && (
                                    <option value={PERIOD_CURRENT}>
                                        Mois en cours{usagePeriods.current.is_partial ? ' (partiel)' : ''}
                                    </option>
                                )}
                                {usagePeriods.archived.map((o) => (
                                    <option key={o.key} value={o.key}>
                                        {o.label}{o.is_partial ? ' (partiel)' : ''}
                                    </option>
                                ))}
                            </select>
                        </div>
                    </header>

                    {usageLoading ? (
                        <div style={{ padding: 32, textAlign: 'center', color: '#94a3b8' }}>
                            <i className="fa-solid fa-spinner fa-spin" style={{ marginRight: 6 }} />Chargement…
                        </div>
                    ) : usageTop.length === 0 ? (
                        <div style={{ padding: 40, textAlign: 'center' }}>
                            <i className="fa-solid fa-chart-simple" style={{ fontSize: 36, color: '#e5e7eb', marginBottom: 12 }} />
                            <p style={{ fontSize: 15, fontWeight: 500, color: '#6b7280', margin: 0 }}>
                                Aucune utilisation enregistrée pour cette période.
                            </p>
                        </div>
                    ) : (
                        <ul style={{ listStyle: 'none', padding: 0, margin: 0 }}>
                            {(() => {
                                const max = Math.max(...usageTop.map((r) => r.usage_count || 0), 1);
                                return usageTop.map((r, i) => {
                                    const ratio = (r.usage_count / max) * 100;
                                    const accent = i === 0 ? '#ef4444' : i === 1 ? '#f59e0b' : i === 2 ? '#3b82f6' : '#94a3b8';
                                    return (
                                        <li
                                            key={r.id_objet}
                                            onClick={() => navigate(`/equipment/${r.id_objet}`)}
                                            style={{
                                                padding: '14px 0',
                                                display: 'grid',
                                                gridTemplateColumns: '36px 1fr 80px',
                                                alignItems: 'center',
                                                gap: 14,
                                                borderBottom: i === usageTop.length - 1 ? 'none' : '1px solid #f1f5f9',
                                                cursor: 'pointer',
                                            }}
                                        >
                                            <div style={{
                                                width: 32, height: 32, borderRadius: 10,
                                                background: '#f1f5f9', color: accent,
                                                display: 'flex', alignItems: 'center', justifyContent: 'center',
                                                fontWeight: 800, fontSize: 14,
                                            }}>{i + 1}</div>
                                            <div style={{ minWidth: 0 }}>
                                                <p style={{ fontSize: 15, fontWeight: 600, color: '#111827', margin: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                                    {r.nom_marque} {r.nom_model}
                                                </p>
                                                <p style={{ fontSize: 12, color: '#94a3b8', margin: '2px 0 6px 0' }}>{r.type_objet}</p>
                                                <div style={{ height: 6, background: '#f1f5f9', borderRadius: 999, overflow: 'hidden' }}>
                                                    <div style={{ height: '100%', width: `${ratio}%`, background: accent, borderRadius: 999, transition: 'width 0.4s' }} />
                                                </div>
                                            </div>
                                            <div style={{ textAlign: 'right', fontWeight: 700, color: '#0f172a', fontSize: 16, fontVariantNumeric: 'tabular-nums' }}>
                                                {r.usage_count}
                                                <div style={{ fontSize: 11, color: '#94a3b8', fontWeight: 500 }}>usages</div>
                                            </div>
                                        </li>
                                    );
                                });
                            })()}
                        </ul>
                    )}
                </section>
                    );
                })()}
                </>
                )}

            </main>
        </div>

        {/* ─── MODAL CREATION UTILISATEUR ────────────────────────────── */}
        {userModalOpen && (
            <div style={{
                position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
                background: 'rgba(15, 23, 42, 0.6)', backdropFilter: 'blur(4px)',
                display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 9999, padding: 24
            }}>
                <div style={{
                    background: 'white', width: '100%', maxWidth: 450, borderRadius: 20,
                    boxShadow: '0 20px 25px -5px rgba(0, 0, 0, 0.1), 0 8px 10px -6px rgba(0, 0, 0, 0.1)',
                    overflow: 'hidden', display: 'flex', flexDirection: 'column'
                }}>
                    <div style={{ padding: '20px 24px', borderBottom: '1px solid #f1f5f9', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: '#0f172a' }}>Créer un utilisateur</h3>
                        <button onClick={() => setUserModalOpen(false)} style={{ background: 'none', border: 'none', fontSize: 20, color: '#94a3b8', cursor: 'pointer' }}>&times;</button>
                    </div>
                    <form onSubmit={handleCreateUser} style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}>
                        <p style={{ margin: '0 0 8px 0', fontSize: 14, color: '#64748b' }}>
                            Un mot de passe temporaire sera généré et envoyé par e-mail à cet utilisateur.
                        </p>
                        <input type="text" placeholder="Nom" required
                            style={{ padding: '10px 14px', borderRadius: 8, border: '1px solid #cbd5e1', width: '100%' }}
                            value={newUserForm.nom} onChange={e => setNewUserForm({...newUserForm, nom: e.target.value})} />
                        <input type="text" placeholder="Prénom" required
                            style={{ padding: '10px 14px', borderRadius: 8, border: '1px solid #cbd5e1', width: '100%' }}
                            value={newUserForm.prenom} onChange={e => setNewUserForm({...newUserForm, prenom: e.target.value})} />
                        <input type="email" placeholder="Adresse e-mail professionnelle" required
                            style={{ padding: '10px 14px', borderRadius: 8, border: '1px solid #cbd5e1', width: '100%' }}
                            value={newUserForm.email} onChange={e => setNewUserForm({...newUserForm, email: e.target.value})} />
                        
                        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 12, marginTop: 16 }}>
                            <button type="button" onClick={() => setUserModalOpen(false)} style={{ padding: '10px 16px', borderRadius: 8, border: '1px solid #cbd5e1', background: 'white', cursor: 'pointer', fontWeight: 600, color: '#475569' }}>
                                Annuler
                            </button>
                            <button type="submit" disabled={userActionLoading} style={{ padding: '10px 16px', borderRadius: 8, border: 'none', background: '#3b82f6', color: '#ffffff', cursor: 'pointer', fontWeight: 600 }}>
                                {userActionLoading ? 'Création...' : 'Créer et Envoyer E-mail'}
                            </button>
                        </div>
                    </form>
                </div>
            </div>
        )}

        {/* ─── MODAL IMPORT EXCEL ────────────────────────────────────── */}
        {uploadModalOpen && (
            <div style={{
                position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
                background: 'rgba(15, 23, 42, 0.6)', backdropFilter: 'blur(4px)',
                display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 9999, padding: 24,
            }}>
                <div style={{
                    background: 'white', width: '100%', maxWidth: 560, borderRadius: 20,
                    boxShadow: '0 20px 25px -5px rgba(0,0,0,0.1), 0 8px 10px -6px rgba(0,0,0,0.1)',
                    overflow: 'hidden', display: 'flex', flexDirection: 'column', maxHeight: '90vh',
                }}>
                    <div style={{ padding: '20px 24px', borderBottom: '1px solid #f1f5f9', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700, color: '#0f172a' }}>
                            <i className="fa-solid fa-file-excel" style={{ marginRight: 8, color: '#16a34a' }} />
                            Importer des utilisateurs
                        </h3>
                        <button onClick={() => setUploadModalOpen(false)}
                            style={{ background: 'none', border: 'none', fontSize: 20, color: '#94a3b8', cursor: 'pointer' }}>&times;</button>
                    </div>

                    <div style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 16, overflowY: 'auto' }}>
                        <p style={{ margin: 0, fontSize: 14, color: '#64748b' }}>
                            Importez plusieurs utilisateurs en une seule fois via un fichier Excel (<strong>.xlsx</strong>).
                            Chaque ligne crée un compte avec un mot de passe temporaire envoyé par e-mail —
                            même processus que le bouton <strong>Créer un utilisateur</strong>.
                        </p>

                        <div style={{
                            background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 10,
                            padding: '12px 14px', fontSize: 13, color: '#475569',
                        }}>
                            <div style={{ fontWeight: 600, marginBottom: 6, color: '#334155' }}>Colonnes attendues :</div>
                            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                                {['Nom', 'Prenom', 'Email'].map(c => (
                                    <span key={c} style={{ background: 'white', border: '1px solid #cbd5e1', padding: '3px 10px', borderRadius: 999, fontWeight: 600, color: '#1e40af' }}>{c}</span>
                                ))}
                            </div>
                            <button type="button" onClick={handleDownloadTemplate}
                                style={{ marginTop: 10, background: 'none', border: 'none', color: '#2563eb', cursor: 'pointer', fontWeight: 600, fontSize: 13, padding: 0, textDecoration: 'underline' }}>
                                <i className="fa-solid fa-download" style={{ marginRight: 6 }} />
                                Télécharger le modèle
                            </button>
                        </div>

                        {/* Drop zone */}
                        <label
                            onDragOver={(e) => { e.preventDefault(); setUploadDragOver(true); }}
                            onDragLeave={() => setUploadDragOver(false)}
                            onDrop={(e) => {
                                e.preventDefault();
                                setUploadDragOver(false);
                                handleUploadFilePick(e.dataTransfer.files?.[0]);
                            }}
                            style={{
                                display: 'block', textAlign: 'center', padding: '24px 16px',
                                border: `2px dashed ${uploadDragOver ? '#2563eb' : '#cbd5e1'}`,
                                borderRadius: 12, cursor: 'pointer',
                                background: uploadDragOver ? 'rgba(37,99,235,0.05)' : '#f8fafc',
                                transition: 'all 0.2s',
                            }}>
                            <input type="file" accept=".xlsx" style={{ display: 'none' }}
                                onChange={(e) => handleUploadFilePick(e.target.files?.[0])} />
                            <i className="fa-solid fa-cloud-arrow-up" style={{ fontSize: 32, color: '#64748b', marginBottom: 8 }} />
                            <div style={{ fontSize: 14, color: '#334155', fontWeight: 600 }}>
                                {uploadFile ? uploadFile.name : 'Glissez votre fichier ici ou cliquez pour parcourir'}
                            </div>
                            <div style={{ fontSize: 12, color: '#94a3b8', marginTop: 4 }}>
                                Format accepté : .xlsx
                            </div>
                        </label>

                        {uploadError && (
                            <div style={{ background: '#fee2e2', border: '1px solid #fecaca', color: '#991b1b', padding: '10px 14px', borderRadius: 8, fontSize: 13 }}>
                                <i className="fa-solid fa-circle-exclamation" style={{ marginRight: 6 }} />
                                {uploadError}
                            </div>
                        )}

                        {uploadResult && (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                                <div style={{
                                    background: uploadResult.created > 0 ? '#dcfce7' : '#fef9c3',
                                    border: `1px solid ${uploadResult.created > 0 ? '#bbf7d0' : '#fde68a'}`,
                                    color: uploadResult.created > 0 ? '#166534' : '#854d0e',
                                    padding: '10px 14px', borderRadius: 8, fontSize: 13,
                                }}>
                                    <i className={`fa-solid ${uploadResult.created > 0 ? 'fa-circle-check' : 'fa-circle-info'}`} style={{ marginRight: 6 }} />
                                    <strong>{uploadResult.created}</strong> utilisateur{uploadResult.created > 1 ? 's' : ''} créé{uploadResult.created > 1 ? 's' : ''} sur <strong>{uploadResult.total_rows}</strong> ligne{uploadResult.total_rows > 1 ? 's' : ''} traitée{uploadResult.total_rows > 1 ? 's' : ''}.
                                    {uploadResult.errors?.length > 0 && (
                                        <span> — <strong>{uploadResult.errors.length}</strong> erreur{uploadResult.errors.length > 1 ? 's' : ''}.</span>
                                    )}
                                </div>

                                {uploadResult.errors?.length > 0 && (
                                    <div style={{ background: '#fff1f2', border: '1px solid #fecdd3', borderRadius: 8, maxHeight: 180, overflowY: 'auto' }}>
                                        <table style={{ width: '100%', fontSize: 12, borderCollapse: 'collapse' }}>
                                            <thead style={{ background: '#fee2e2', position: 'sticky', top: 0 }}>
                                                <tr>
                                                    <th style={{ padding: '6px 10px', textAlign: 'left', color: '#991b1b' }}>Ligne</th>
                                                    <th style={{ padding: '6px 10px', textAlign: 'left', color: '#991b1b' }}>Email</th>
                                                    <th style={{ padding: '6px 10px', textAlign: 'left', color: '#991b1b' }}>Erreur</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {uploadResult.errors.map((err, i) => (
                                                    <tr key={i} style={{ borderTop: '1px solid #fecdd3' }}>
                                                        <td style={{ padding: '6px 10px', fontWeight: 600, color: '#991b1b' }}>{err.row}</td>
                                                        <td style={{ padding: '6px 10px', color: '#475569' }}>{err.email || '—'}</td>
                                                        <td style={{ padding: '6px 10px', color: '#7f1d1d' }}>{err.error}</td>
                                                    </tr>
                                                ))}
                                            </tbody>
                                        </table>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>

                    <div style={{ padding: '16px 24px', borderTop: '1px solid #f1f5f9', display: 'flex', justifyContent: 'flex-end', gap: 12 }}>
                        <button type="button" onClick={() => setUploadModalOpen(false)}
                            style={{ padding: '10px 16px', borderRadius: 8, border: '1px solid #cbd5e1', background: 'white', cursor: 'pointer', fontWeight: 600, color: '#475569' }}>
                            {uploadResult ? 'Fermer' : 'Annuler'}
                        </button>
                        {!uploadResult && (
                            <button type="button" onClick={handleUploadSubmit}
                                disabled={!uploadFile || uploadInProgress}
                                style={{
                                    padding: '10px 18px', borderRadius: 8, border: 'none',
                                    background: (!uploadFile || uploadInProgress) ? '#94a3b8' : '#2563eb',
                                    color: '#ffffff', cursor: (!uploadFile || uploadInProgress) ? 'not-allowed' : 'pointer',
                                    fontWeight: 600,
                                }}>
                                {uploadInProgress ? (
                                    <><i className="fa-solid fa-spinner fa-spin" style={{ marginRight: 6 }} /> Import en cours…</>
                                ) : (
                                    <><i className="fa-solid fa-upload" style={{ marginRight: 6 }} /> Lancer l'import</>
                                )}
                            </button>
                        )}
                    </div>
                </div>
            </div>
        )}
        {/* ─── MODAL GÉNÉRIQUE (LISTE ÉQUIPEMENTS PAR STATUT) ────────── */}
        {modal.isOpen && (
            <div style={{
                position: 'fixed', top: 0, left: 0, right: 0, bottom: 0,
                background: 'rgba(15, 23, 42, 0.6)', backdropFilter: 'blur(8px)',
                display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 10000, padding: 24
            }}>
                <div style={{
                    background: 'white', width: '100%', maxWidth: 800, borderRadius: 24,
                    boxShadow: '0 25px 50px -12px rgba(0, 0, 0, 0.25)',
                    overflow: 'hidden', display: 'flex', flexDirection: 'column', maxHeight: '85vh'
                }}>
                    <div style={{ padding: '24px 32px', borderBottom: '1px solid #f1f5f9', display: 'flex', justifyContent: 'space-between', alignItems: 'center', background: '#f8fafc' }}>
                        <div>
                            <h3 style={{ margin: 0, fontSize: 20, fontWeight: 800, color: '#0f172a' }}>{modal.title}</h3>
                            <p style={{ margin: '4px 0 0 0', fontSize: 13, color: '#64748b', fontWeight: 500 }}>{modal.data.length} équipement{modal.data.length > 1 ? 's' : ''} trouvé{modal.data.length > 1 ? 's' : ''}</p>
                        </div>
                        <button onClick={closeModal} style={{ width: 36, height: 36, borderRadius: '50%', background: '#fff', border: '1px solid #e2e8f0', fontSize: 20, color: '#94a3b8', cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center', transition: 'all 0.2s' }} onMouseEnter={(e) => e.currentTarget.style.color = '#ef4444'}>&times;</button>
                    </div>

                    <div style={{ flex: 1, overflowY: 'auto', padding: '0 32px' }}>
                        {modal.data.length > 0 ? (
                            <table style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'left' }}>
                                <thead>
                                    <tr style={{ color: '#64748b', fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.05em', borderBottom: '2px solid #f1f5f9' }}>
                                        <th style={{ padding: '20px 12px', fontWeight: 700 }}>Marque & Modèle</th>
                                        <th style={{ padding: '20px 12px', fontWeight: 700 }}>Adresses Réseau</th>
                                        <th style={{ padding: '20px 12px', fontWeight: 700 }}>Statut</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {modal.data.map((item, i) => {
                                        const liveStatut = getStatus(item.id) ?? item.statut;
                                        return (
                                            <tr key={i} 
                                                style={{ borderBottom: i === modal.data.length - 1 ? 'none' : '1px solid #f1f5f9', cursor: 'pointer', transition: 'background 0.2s' }}
                                                onClick={() => { navigate(`/equipment/${item.id}`); closeModal(); }}
                                                onMouseEnter={(e) => { e.currentTarget.style.background = '#f8fafc'; }}
                                                onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; }}
                                            >
                                                <td style={{ padding: '20px 12px' }}>
                                                    <div style={{ fontSize: 15, fontWeight: 700, color: '#111827' }}>{item.marque}</div>
                                                    <div style={{ fontSize: 13, color: '#64748b', fontWeight: 500 }}>{item.modele}</div>
                                                </td>
                                                <td style={{ padding: '20px 12px' }}>
                                                    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                                                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#475569', fontSize: 12, fontFamily: 'monospace' }}>
                                                            <i className="fa-solid fa-microchip" style={{ width: 14, color: '#94a3b8' }} /> {item.mac || '—'}
                                                        </div>
                                                        {item.ip && (
                                                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: '#475569', fontSize: 12, fontFamily: 'monospace' }}>
                                                                <i className="fa-solid fa-network-wired" style={{ width: 14, color: '#94a3b8' }} /> {item.ip}
                                                            </div>
                                                        )}
                                                    </div>
                                                </td>
                                                <td style={{ padding: '20px 12px' }}>
                                                    <span style={{
                                                        padding: '6px 14px', borderRadius: 999, fontSize: 12, fontWeight: 700, display: 'inline-flex', alignItems: 'center', gap: 8,
                                                        background: String(liveStatut).toLowerCase().includes('dispo') ? '#dcfce7' : String(liveStatut).toLowerCase().includes('occup') ? '#fef3c7' : '#fee2e2',
                                                        color: String(liveStatut).toLowerCase().includes('dispo') ? '#166534' : String(liveStatut).toLowerCase().includes('occup') ? '#92400e' : '#991b1b',
                                                        border: `1px solid ${String(liveStatut).toLowerCase().includes('dispo') ? '#bbf7d0' : String(liveStatut).toLowerCase().includes('occup') ? '#fde68a' : '#fecaca'}`
                                                    }}>
                                                        <span style={{ width: 8, height: 8, borderRadius: '50%',
                                                            background: String(liveStatut).toLowerCase().includes('dispo') ? '#22c55e' : String(liveStatut).toLowerCase().includes('occup') ? '#f59e0b' : '#ef4444' }} />
                                                        {liveStatut}
                                                    </span>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        ) : (
                            <div style={{ padding: 64, textAlign: 'center' }}>
                                <i className="fa-solid fa-box-open" style={{ fontSize: 48, color: '#e5e7eb', marginBottom: 16 }} />
                                <p style={{ fontSize: 16, color: '#64748b', fontWeight: 500 }}>Aucun équipement trouvé pour ce statut.</p>
                            </div>
                        )}
                    </div>
                    
                    <div style={{ padding: '24px 32px', borderTop: '1px solid #f1f5f9', display: 'flex', justifyContent: 'flex-end', background: '#f8fafc' }}>
                        <button onClick={closeModal} style={{ padding: '10px 24px', borderRadius: 12, border: '1px solid #cbd5e1', background: 'white', cursor: 'pointer', fontWeight: 700, color: '#475569', transition: 'all 0.2s' }} onMouseEnter={(e) => e.currentTarget.style.background = '#f1f5f9'}>Fermer</button>
                    </div>
                </div>
            </div>
        )}
        </>
    );
}

