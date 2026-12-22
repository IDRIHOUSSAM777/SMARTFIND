import { useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import api from '../services/api';
import { useI18n } from '../i18n';
import ThemedBackground from '../components/ThemedBackground';

// Signup en 2 étapes :
//   1) Form infos → POST /signup/request  (envoie OTP par email, AUCUN user créé)
//   2) Saisie code → POST /signup/confirm (vérifie OTP + crée user en BDD pending)
//
// Avantage architectural : si l'user abandonne après l'étape 1, rien n'est
// persisté. Pas de comptes fantômes à nettoyer.

const Signup = () => {
  const { t } = useI18n();
  const navigate = useNavigate();

  const [step, setStep] = useState('info'); // 'info' | 'code'
  const [formData, setFormData] = useState({ nom: '', prenom: '', email: '', password: '' });
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');
  const [loading, setLoading] = useState(false);

  const submitInfo = async (e) => {
    e.preventDefault();
    if (loading) return;
    setError(''); setInfo(''); setLoading(true);
    try {
      await api.post('/signup/request', formData);
      setStep('code');
      setInfo('Un code de vérification a été envoyé à ton email. Saisis-le ci-dessous pour finaliser la création du compte.');
    } catch (err) {
      handleErr(err);
    } finally { setLoading(false); }
  };

  const submitCode = async (e) => {
    e.preventDefault();
    if (loading) return;
    setError(''); setLoading(true);
    try {
      await api.post('/signup/confirm', { ...formData, code: code.trim() });
      // Compte créé + en attente d'approbation admin
      navigate('/login', { state: { verified: true, pending: true } });
    } catch (err) {
      handleErr(err);
    } finally { setLoading(false); }
  };

  const resendCode = async () => {
    setError(''); setInfo(''); setLoading(true);
    try {
      await api.post('/signup/request', formData);
      setInfo('Nouveau code envoyé.');
    } catch (err) { handleErr(err); }
    finally { setLoading(false); }
  };

  const handleErr = (err) => {
    if (err.response?.status === 429) {
      setError('Trop de tentatives. Réessaie dans une minute.');
    } else {
      const detail = err.response?.data?.detail;
      setError(Array.isArray(detail) ? detail[0].msg : (detail || t('auth.signupError') || 'Erreur'));
    }
  };

  return (
    <>
      <ThemedBackground showLogo={false} />
      <div className="welcome-logo-fixed">
        <div className="welcome-logo">
          <span className="logo-strong">SMART</span>
          <span className="logo-soft">FIND</span>
        </div>
      </div>
      <div className="auth-wrapper">
        <div className="card auth-card">
          <div className="auth-brand">
            <div className="welcome-logo">
              <span className="logo-strong">SMART</span>
              <span className="logo-soft">FIND</span>
            </div>
          </div>

          <h2>{step === 'info' ? t('auth.signup') : 'Vérification email'}</h2>

          {error && <div className="chip chip-busy" style={{ width: '100%', justifyContent: 'center', marginBottom: 16 }}>{error}</div>}
          {info && !error && <div style={{ background: 'rgba(16,185,129,0.1)', color: '#10b981', padding: 12, borderRadius: 10, marginBottom: 16, fontSize: 13, textAlign: 'center' }}>{info}</div>}

          {step === 'info' && (
            <form onSubmit={submitInfo} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div style={{ display: 'flex', gap: 10 }}>
                <input className="input" placeholder={t('auth.lastName')} value={formData.nom}
                  onChange={e => setFormData({ ...formData, nom: e.target.value })} required style={{ flex: 1 }} />
                <input className="input" placeholder={t('auth.firstName')} value={formData.prenom}
                  onChange={e => setFormData({ ...formData, prenom: e.target.value })} required style={{ flex: 1 }} />
              </div>
              <input type="email" className="input" placeholder={t('auth.email')} value={formData.email}
                onChange={e => setFormData({ ...formData, email: e.target.value })} required />
              <input type="password" className="input" placeholder={t('auth.password')} value={formData.password}
                onChange={e => setFormData({ ...formData, password: e.target.value })} required />
              <button type="submit" className="btn btn-primary" style={{ width: '100%' }} disabled={loading}>
                {loading ? 'Envoi du code…' : 'Continuer →'}
              </button>
            </form>
          )}

          {step === 'code' && (
            <form onSubmit={submitCode} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div style={{ fontSize: 13, color: 'var(--muted)', textAlign: 'center', marginBottom: 4 }}>
                Code envoyé à <strong>{formData.email}</strong>
              </div>
              <input
                className="input"
                placeholder="Code de vérification"
                value={code}
                onChange={e => setCode(e.target.value)}
                required
                inputMode="numeric"
                autoFocus
                style={{ textAlign: 'center', fontSize: 18, letterSpacing: 4, fontFamily: 'monospace' }}
              />
              <button type="submit" className="btn btn-primary" style={{ width: '100%' }} disabled={loading || !code.trim()}>
                {loading ? 'Création du compte…' : 'Créer mon compte'}
              </button>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13 }}>
                <button type="button" onClick={() => { setStep('info'); setError(''); setInfo(''); }}
                  style={{ background: 'none', border: 'none', color: 'var(--muted)', cursor: 'pointer' }}>
                  ← Modifier les infos
                </button>
                <button type="button" onClick={resendCode} disabled={loading}
                  style={{ background: 'none', border: 'none', color: 'var(--primary)', cursor: 'pointer' }}>
                  Renvoyer le code
                </button>
              </div>
            </form>
          )}

          <Link to="/login" className="auth-link" style={{ marginTop: 16 }}>{t('auth.alreadyAccount')}</Link>
        </div>
      </div>
    </>
  );
};

export default Signup;
