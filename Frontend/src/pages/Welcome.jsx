import { Link, useNavigate } from 'react-router-dom';
import { useEffect } from 'react';
import ThemedBackground from '../components/ThemedBackground';

/**
 * Page d'accueil publique (landing) — affichée quand l'utilisateur n'est pas
 * connecté. Présente le concept SmartFind, le logo en grand, et oriente vers
 * la connexion ou l'inscription. Si un token est déjà en localStorage,
 * redirige immédiatement vers la home pour éviter une étape inutile.
 */
const Welcome = () => {
  const navigate = useNavigate();

  useEffect(() => {
    if (localStorage.getItem('access_token')) {
      navigate('/', { replace: true });
    }
  }, [navigate]);

  return (
    <>
      <ThemedBackground showLogo={false} />
      <main className="welcome-page">
        <header className="welcome-topbar">
          <div aria-hidden="true" />
          <div className="welcome-logo">
            <span className="logo-strong">SMART</span>
            <span className="logo-soft">FIND</span>
          </div>
        </header>

        <section className="welcome-hero">
          <span className="welcome-pill">
            <i className="fa-solid fa-sparkles" /> Localisation intelligente d'équipements
          </span>
          <h1 className="welcome-title">
            Trouvez tout, partout dans votre&nbsp;
            <span className="welcome-title-accent">bâtiment intelligent</span>.
          </h1>
          <p className="welcome-subtitle">
            SmartFind combine recherche multilingue, plan 2D interactif et
            alertes IoT temps réel pour vous indiquer où se trouve chaque
            équipement, son statut, et comment l'atteindre — en quelques
            secondes.
          </p>
          <div className="welcome-cta">
            <Link to="/signup" className="welcome-btn-primary">
              <i className="fa-solid fa-user-plus" /> Sign Up
            </Link>
            <Link to="/login" className="welcome-btn-secondary">
              <i className="fa-solid fa-right-to-bracket" /> Login
            </Link>
          </div>

          <div className="welcome-features">
            <article className="welcome-feature-card">
              <div className="welcome-feature-icon">
                <i className="fa-solid fa-magnifying-glass" />
              </div>
              <h3 className="welcome-feature-title">Recherche multilingue</h3>
              <p className="welcome-feature-desc">
                Tapez en français, anglais ou arabe. Notre moteur sémantique
                intelligent interprète vos intentions, gère les synonymes et
                localise avec précision l'équipement recherché.
              </p>
            </article>

            <article className="welcome-feature-card">
              <div className="welcome-feature-icon">
                <i className="fa-solid fa-map-location-dot" />
              </div>
              <h3 className="welcome-feature-title">Carte 2D interactive</h3>
              <p className="welcome-feature-desc">
                Visualisez chaque étage, chaque salle, et la distance de
                marche réelle jusqu'à l'équipement — escaliers compris.
              </p>
            </article>

            <article className="welcome-feature-card">
              <div className="welcome-feature-icon">
                <i className="fa-solid fa-bell" />
              </div>
              <h3 className="welcome-feature-title">Alertes IoT temps réel</h3>
              <p className="welcome-feature-desc">
                Pannes détectées automatiquement par heartbeat, signalements
                utilisateur, statuts diffusés instantanément à toute l'équipe
                via WebSocket.
              </p>
            </article>
          </div>
        </section>

        <footer className="welcome-footer">
          © 2026 SmartFind — Projet de Fin d'Études, USTHB
        </footer>
      </main>
    </>
  );
};

export default Welcome;
