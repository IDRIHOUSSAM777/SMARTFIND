import { useState, useEffect, useMemo } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import api from '../services/api';
import FloorPlanMap from '../components/FloorPlanMap';

const EditEquipment = () => {
    const { id } = useParams();
    const navigate = useNavigate();

    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');

    const [salles, setSalles] = useState([]);
    const [types, setTypes] = useState([]);
    const [fonctionnalitesDispo, setFonctionnalitesDispo] = useState([]);
    const [formData, setFormData] = useState({
        nom_marque: '', nom_model: '', type_objet: '', description: '', mac_adresse: '', ip_adress: '', id_salle: '', pos_x: null, pos_y: null, photo: null, fonctionnalites: [], statut: ''
    });
    const [newFonc, setNewFonc] = useState('');

    useEffect(() => {
        const fetchSelects = async () => {
            try {
                const [sRes, tRes, fRes] = await Promise.all([
                    api.get('/salles'),
                    api.get('/types'),
                    api.get('/fonctionnalites')
                ]);
                setSalles(sRes.data);
                setTypes(tRes.data);
                setFonctionnalitesDispo(fRes.data);
            } catch (err) {
                console.error(err);
            }
        };

        const fetchEquipment = async () => {
            try {
                const res = await api.get(`/objets/${id}`);
                const eq = res.data;
                setFormData({
                    nom_marque: eq.nom_marque || '',
                    nom_model: eq.nom_model || '',
                    type_objet: eq.type_objet || '',
                    description: eq.description || '',
                    mac_adresse: eq.mac_adresse || '',
                    ip_adress: eq.ip_adress || '',
                    id_salle: eq.id_salle || '',
                    pos_x: eq.pos_x,
                    pos_y: eq.pos_y,
                    photo: null,
                    // Le backend expose le statut sous la clé `status` dans
                    // EquipmentDetailsResponse (schemas.py). On retombe sur
                    // `statut` au cas où d'autres endpoints l'exposent ainsi.
                    statut: eq.status || eq.statut || '',
                    fonctionnalites: eq.fonctionnalites ? eq.fonctionnalites.map(f => f.nom || f) : [],
                });
                setLoading(false);
            } catch (err) {
                setError('Erreur lors du chargement de l\'équipement');
                setLoading(false);
            }
        };

        fetchSelects().then(fetchEquipment);
    }, [id]);

    // Étage courant — déduit de la salle sélectionnée. L'admin peut le changer
    // pour replacer l'objet sur un autre étage ; la sélection de salle est
    // ensuite remise à zéro pour forcer un clic dans le nouveau plan.
    const currentSalle = useMemo(
        () => salles.find(s => String(s.id_salle) === String(formData.id_salle)),
        [salles, formData.id_salle]
    );
    const [selectedEtage, setSelectedEtage] = useState(null);
    useEffect(() => {
        if (selectedEtage == null && currentSalle) {
            setSelectedEtage(currentSalle.num_etage);
        }
    }, [currentSalle, selectedEtage]);

    const etagesDisponibles = useMemo(() => {
        const set = new Set(salles.map(s => s.num_etage));
        return Array.from(set).sort((a, b) => a - b);
    }, [salles]);

    const handleUpdateSubmit = async (e) => {
        e.preventDefault();
        try {
            const fonctionnalitesList = Array.isArray(formData.fonctionnalites)
                ? formData.fonctionnalites.map(f => String(f).trim()).filter(f => f)
                : [];

            const payload = {
                nom_marque: formData.nom_marque,
                nom_model: formData.nom_model,
                type_objet: formData.type_objet,
                description: formData.description,
                mac_adresse: formData.mac_adresse,
                ip_adress: formData.ip_adress,
                id_salle: parseInt(formData.id_salle),
                pos_x: formData.pos_x,
                pos_y: formData.pos_y,
                statut: formData.statut,
                fonctionnalites: fonctionnalitesList,
                supports_wol: !!(formData.mac_adresse || '').trim(),
            };

            await api.put(`/objets/${id}`, payload);

            if (formData.photo) {
                const photoData = new FormData();
                photoData.append('file', formData.photo);
                await api.post(`/objets/${id}/upload-photo`, photoData, {
                    headers: { 'Content-Type': 'multipart/form-data' }
                });
            }

            alert("Équipement modifié avec succès !");
            navigate(`/equipment/${id}`);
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
            alert(`Erreur lors de la modification (HTTP ${status || '?'}) :\n${msg}`);
            console.error('PUT /objets failed:', err);
        }
    };

    if (loading) return <div className="page-pad container text-center">Chargement...</div>;
    if (error) return <div className="page-pad container text-center text-red-500">{error}</div>;

    return (
        <main className="page-pad">
            <div className="container">
                <section className="card admin">
                    <div style={{ display: 'flex', alignItems: 'center', gap: '15px', marginBottom: '30px' }}>
                        <button className="icon-btn" onClick={() => navigate(-1)} style={{ background: '#f1f5f9' }}>
                            <i className="fa-solid fa-arrow-left" />
                        </button>
                        <div>
                            <h1 className="section-title" style={{ margin: 0 }}>Modifier un équipement</h1>
                            <p className="subtitle" style={{ margin: 0 }}>Mettez à jour les détails ou l'emplacement de l'objet.</p>
                        </div>
                    </div>

                    <form onSubmit={handleUpdateSubmit} style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: '15px' }}>
                            <input required type="text" placeholder="Marque (ex: HP, Cisco)" className="input" value={formData.nom_marque} onChange={e => setFormData({ ...formData, nom_marque: e.target.value })} />
                            <input required type="text" placeholder="Modèle (ex: LaserJet 1020)" className="input" value={formData.nom_model} onChange={e => setFormData({ ...formData, nom_model: e.target.value })} />
                            <div>
                                <input required list="types-list" placeholder="Type (ex: Imprimante, Routeur)" className="input" style={{ width: '100%' }} value={formData.type_objet} onChange={e => setFormData({ ...formData, type_objet: e.target.value })} />
                                <datalist id="types-list">
                                    {types.map((t, idx) => <option key={idx} value={t} />)}
                                </datalist>
                            </div>

                            <select required className="input" value={formData.statut} onChange={e => setFormData({ ...formData, statut: e.target.value })}>
                                <option value="">-- Statut de l'appareil --</option>
                                <option value="Disponible">🟢 Disponible</option>
                                <option value="Occupé">🟠 Occupé</option>
                                <option value="Panne">🔴 En Panne</option>
                                <option value="Quarantaine">🟣 Quarantaine</option>
                            </select>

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
                                        className="btn btn-secondary"
                                        style={{ padding: '8px 15px', color: 'black' }}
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
                                <label style={{ fontSize: '0.85rem', color: '#6b7280', fontWeight: 'bold', marginLeft: '4px' }}>Nouvelle photo (laisse vide pour conserver l'actuelle)</label>
                                <input type="file" accept="image/*" className="input" style={{ padding: '8px' }} onChange={e => setFormData({ ...formData, photo: e.target.files[0] })} />
                            </div>
                        </div>

                        <textarea placeholder="Description optionnelle..." className="input" style={{ width: '100%', minHeight: '80px' }} value={formData.description} onChange={e => setFormData({ ...formData, description: e.target.value })} />

                        <div>
                            <h3 style={{ fontSize: '1.1rem', color: '#4b5563', marginBottom: '10px', borderBottom: '1px solid #e5e7eb', paddingBottom: '5px' }}>Localisation & Placement Interactif</h3>

                            <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginBottom: '15px', flexWrap: 'wrap' }}>
                                <label style={{ fontWeight: 600, color: '#374151' }}>Étage :</label>
                                <select className="input" style={{ minWidth: '160px' }} value={selectedEtage ?? ''}
                                    onChange={e => {
                                        const newEt = Number(e.target.value);
                                        setSelectedEtage(newEt);
                                        // Si on change d'étage, on invalide la salle/position courante :
                                        // l'admin doit cliquer dans le nouveau plan pour replacer l'objet.
                                        if (currentSalle && currentSalle.num_etage !== newEt) {
                                            setFormData(fd => ({ ...fd, id_salle: '', pos_x: null, pos_y: null }));
                                        }
                                    }}>
                                    <option value="" disabled>-- Sélectionnez --</option>
                                    {etagesDisponibles.map(et => <option key={et} value={et}>Étage {et}</option>)}
                                </select>

                                {currentSalle && (
                                    <span style={{ fontSize: '0.9rem', color: '#475569' }}>
                                        Salle actuelle : <strong>{currentSalle.nom_salle}</strong>
                                    </span>
                                )}
                            </div>

                            <div style={{ textAlign: 'center' }}>
                                <p style={{ fontSize: '0.95rem', color: '#6b7280', marginBottom: '12px' }}>Cliquez sur une salle du plan pour placer l'objet précisément :</p>
                                <div style={{ position: 'relative', width: '100%', height: '420px', backgroundColor: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: '12px', overflow: 'hidden' }}>
                                    {selectedEtage != null ? (
                                        <FloorPlanMap
                                            etage={selectedEtage}
                                            salles={salles}
                                            mode="place"
                                            value={formData.id_salle ? { id_salle: Number(formData.id_salle), pos_x: formData.pos_x, pos_y: formData.pos_y } : null}
                                            onChange={(pos) => setFormData({ ...formData, id_salle: pos.id_salle, pos_x: pos.pos_x, pos_y: pos.pos_y })}
                                        />
                                    ) : (
                                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#94a3b8' }}>
                                            Sélectionnez un étage pour afficher le plan.
                                        </div>
                                    )}
                                </div>

                                {currentSalle && typeof formData.pos_x === 'number' && typeof formData.pos_y === 'number' && (
                                    <div style={{ marginTop: '15px', fontSize: '0.9rem', color: '#059669', fontWeight: 'bold', background: '#d1fae5', padding: '10px', borderRadius: '8px', display: 'inline-block' }}>
                                        📍 Emplacement : {currentSalle.nom_salle} ({formData.pos_x.toFixed(1)}%, {formData.pos_y.toFixed(1)}%)
                                    </div>
                                )}
                            </div>
                        </div>

                        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '15px', marginTop: '20px', borderTop: '1px solid #e5e7eb', paddingTop: '20px' }}>
                            <button type="submit" className="btn btn-primary" style={{ background: 'var(--primary)', color: '#ffffff', padding: '15px 35px', fontSize: '1.1rem' }}>
                                Mettre à jour l'équipement <i className="fa-solid fa-check" style={{ marginLeft: '8px' }}></i>
                            </button>
                        </div>
                    </form>
                </section>
            </div>
        </main>
    );
};
export default EditEquipment;
