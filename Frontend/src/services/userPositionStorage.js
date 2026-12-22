/**
 * Storage helper for the user's position on the building map.
 *
 * Why scoped storage : la clé historique `smartfind_user_pos` était
 * commune à tout le navigateur. Quand plusieurs comptes se loguent sur
 * la même machine (utilisateur + admin par exemple), leurs positions
 * s'écrasaient mutuellement — le bug critique. On scope désormais la
 * clé par identifiant utilisateur (subject du JWT, soit l'email).
 *
 * Format des clés :
 *   smartfind_user_pos:<sub>            ← une par compte (nouveau)
 *   smartfind_user_pos                  ← clé legacy globale (purgée)
 *
 * Réaction live (autres composants) :
 *   - À chaque `setUserPosition`, on dispatch `smartfind:position:set`
 *     (l'event `storage` natif ne se déclenche pas dans l'onglet courant).
 *   - Les listeners qui surveillent la position doivent vérifier que
 *     l'évènement `storage` concerne BIEN la clé du user courant via
 *     `isPositionKeyForCurrentUser(eventKey)`.
 */

export const LEGACY_POSITION_KEY = 'smartfind_user_pos';
const SCOPED_PREFIX = 'smartfind_user_pos:';

/**
 * Décode le JWT stocké dans access_token et renvoie son `sub`
 * (= email du compte). Renvoie null si pas de token ou JWT invalide.
 */
function getCurrentSubject() {
  const token = localStorage.getItem('access_token');
  if (!token) return null;
  try {
    const payload = JSON.parse(atob(token.split('.')[1]));
    const sub = payload?.sub;
    return sub ? String(sub).toLowerCase() : null;
  } catch {
    return null;
  }
}

/**
 * Construit la clé localStorage scopée pour le user courant.
 * Renvoie null si pas de user identifiable (déconnecté, JWT cassé).
 */
function getScopedKey() {
  const sub = getCurrentSubject();
  return sub ? `${SCOPED_PREFIX}${sub}` : null;
}

/**
 * Vérifie qu'une clé reçue dans un event `storage` est bien la clé
 * du user courant (utile pour ignorer les events qui concernent un
 * autre compte resté en arrière-plan).
 */
export function isPositionKeyForCurrentUser(eventKey) {
  if (!eventKey) return false;
  const scoped = getScopedKey();
  return scoped !== null && eventKey === scoped;
}

/**
 * Lit la position du user courant. Renvoie l'objet `{x, y, etage}`
 * ou null. Fail-safe — n'importe quelle exception (token cassé, JSON
 * corrompu, etc.) renvoie null.
 */
export function getUserPosition() {
  const key = getScopedKey();
  if (!key) return null;
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/**
 * Écrit la position du user courant. Purge en même temps l'ancienne
 * clé non-scopée pour éviter qu'elle ne pollue d'autres comptes.
 * Dispatch l'évènement `smartfind:position:set` pour les composants
 * du même onglet (où `storage` ne fire pas).
 */
export function setUserPosition(position) {
  const key = getScopedKey();
  if (!key) return false;
  try {
    localStorage.setItem(key, JSON.stringify(position));
    // Purge l'ancienne clé globale — un seul write suffit, on évite
    // de re-déclencher si elle n'existe déjà plus.
    if (localStorage.getItem(LEGACY_POSITION_KEY) !== null) {
      localStorage.removeItem(LEGACY_POSITION_KEY);
    }
    window.dispatchEvent(new Event('smartfind:position:set'));
    return true;
  } catch {
    return false;
  }
}

/**
 * Efface la position du user courant. Conservé pour symétrie / future
 * commande « réinitialiser ma position » dans le UI.
 */
export function clearUserPosition() {
  const key = getScopedKey();
  if (!key) return false;
  try {
    localStorage.removeItem(key);
    window.dispatchEvent(new Event('smartfind:position:set'));
    return true;
  } catch {
    return false;
  }
}
