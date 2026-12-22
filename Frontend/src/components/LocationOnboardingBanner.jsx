import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  getUserPosition,
  isPositionKeyForCurrentUser,
  LEGACY_POSITION_KEY,
} from '../services/userPositionStorage';

/**
 * Bannière d'onboarding affichée à un utilisateur connecté tant qu'il
 * n'a pas configuré sa position sur la carte (clé localStorage
 * `smartfind_user_pos`).
 *
 * Règles d'affichage :
 *   - Caché si pas de token (utilisateur non connecté → écrans publics).
 *   - Caché sur les pages publiques (welcome / login / signup / verify / forgot).
 *   - Caché sur /carte (l'utilisateur est déjà en train de configurer).
 *   - Caché sur le shell admin /admin/* — la position utilisateur sert le
 *     ranking de proximité des recherches côté utilisateur final, l'admin
 *     n'en a pas besoin pour ses tâches CRUD.
 *   - Pas de bouton « fermer » : la bannière reste épinglée tant que la
 *     position n'est pas saisie (exigence produit : ne pas oublier).
 *
 * Réactions live :
 *   - `storage` (autres onglets) : la position est sauvée ailleurs → on disparaît.
 *   - `smartfind:position:set` (même onglet) : event custom dispatché par
 *     Carte.confirmUserLocation après le setItem — instantané, pas besoin
 *     d'attendre un changement de route.
 */
export default function LocationOnboardingBanner() {
  const navigate = useNavigate();
  const location = useLocation();

  const [hasPosition, setHasPosition] = useState(() => Boolean(getUserPosition()));
  const [hasToken, setHasToken] = useState(() =>
    Boolean(localStorage.getItem('access_token'))
  );

  useEffect(() => {
    // Cross-tab + cross-event sync. `storage` ne se déclenche pas dans
    // l'onglet qui a fait l'écriture — d'où l'event custom complémentaire.
    const onStorage = (e) => {
      // On filtre les events `storage` : seuls ceux qui concernent la clé
      // de position du USER COURANT comptent. La clé legacy globale (avant
      // le fix d'isolation) est aussi acceptée pour couvrir une migration
      // en cours côté autre onglet.
      if (
        isPositionKeyForCurrentUser(e.key) ||
        e.key === LEGACY_POSITION_KEY
      ) {
        setHasPosition(Boolean(getUserPosition()));
      }
      if (e.key === 'access_token') {
        setHasToken(Boolean(e.newValue));
        // Le token a changé (login/logout/swap de compte) — on relit la
        // position depuis la NOUVELLE clé scopée.
        setHasPosition(Boolean(getUserPosition()));
      }
    };
    const onPositionSet = () => setHasPosition(Boolean(getUserPosition()));

    window.addEventListener('storage', onStorage);
    window.addEventListener('smartfind:position:set', onPositionSet);
    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener('smartfind:position:set', onPositionSet);
    };
  }, []);

  // Re-sync à chaque navigation : couvre le cas du login (où l'utilisateur
  // vient de poser le token mais aucun event `storage` n'a été tiré dans
  // l'onglet courant) et celui du logout (token retiré côté Profile).
  // CRUCIAL pour le bug d'isolation : quand un autre compte se logge sur
  // le même browser, son JWT remplace le précédent, et `getUserPosition()`
  // lit alors la clé scopée du NOUVEAU compte — pas l'ancien.
  useEffect(() => {
    setHasToken(Boolean(localStorage.getItem('access_token')));
    setHasPosition(Boolean(getUserPosition()));
  }, [location.pathname]);

  const pathname = location.pathname || '/';
  const isPublicRoute =
    pathname === '/welcome' ||
    pathname === '/login' ||
    pathname === '/signup' ||
    pathname.startsWith('/verify-email') ||
    pathname.startsWith('/forgot-password');
  const isCarte = pathname === '/carte';
  const isAdminRoute = pathname.startsWith('/admin');

  // L'admin (compte hardcodé admin@smartfind.com) n'a pas besoin de cette
  // bannière — il ne fait pas de recherche de proximité. On lit le JWT
  // côté client comme dans ChatbotWidget.jsx pour rester cohérent.
  const isAdminUser = (() => {
    if (!hasToken) return false;
    try {
      const token = localStorage.getItem('access_token');
      const payload = JSON.parse(atob(token.split('.')[1]));
      return String(payload?.sub || '').toLowerCase() === 'admin@smartfind.com';
    } catch {
      return false;
    }
  })();

  if (!hasToken || hasPosition || isPublicRoute || isCarte || isAdminRoute || isAdminUser) {
    return null;
  }

  return (
    <div
      role="status"
      aria-live="polite"
      style={{
        position: 'sticky',
        top: 0,
        zIndex: 950, // sous la Navbar (qui sticky aussi) mais au-dessus du contenu
        background: 'linear-gradient(90deg, #dbeafe 0%, #bfdbfe 100%)',
        borderBottom: '1px solid #93c5fd',
        padding: '12px 18px',
        display: 'flex',
        alignItems: 'center',
        gap: 14,
        boxShadow: '0 2px 8px rgba(30, 99, 255, 0.08)',
      }}
    >
      <div
        style={{
          width: 40,
          height: 40,
          borderRadius: 12,
          background: '#1e63ff22',
          color: '#1e40af',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexShrink: 0,
        }}
      >
        <i className="fa-solid fa-location-crosshairs" style={{ fontSize: 20 }} />
      </div>

      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 700, color: '#1e3a8a', fontSize: 15, marginBottom: 2 }}>
          Configurez votre position sur la carte
        </div>
        <div style={{ color: '#1e3a8a', fontSize: 13, lineHeight: 1.4 }}>
          Pour des résultats de recherche triés selon votre proximité, indiquez
          d'abord où vous vous trouvez dans le bâtiment.
        </div>
      </div>

      <button
        onClick={() => navigate('/carte')}
        style={{
          padding: '10px 18px',
          borderRadius: 10,
          fontWeight: 700,
          border: 'none',
          cursor: 'pointer',
          background: '#1e63ff',
          color: '#fff',
          display: 'inline-flex',
          alignItems: 'center',
          gap: 8,
          flexShrink: 0,
          boxShadow: '0 2px 8px rgba(30, 99, 255, 0.25)',
        }}
      >
        <i className="fa-solid fa-map-location-dot" />
        Configurer maintenant
      </button>
    </div>
  );
}
