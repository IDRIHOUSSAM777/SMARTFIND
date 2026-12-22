import axios from 'axios';

// On pointe vers ton Backend FastAPI
// En utilisant VITE_API_URL si elle est définie (ex. pour Docker), sinon sur localhost
const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || `http://${window.location.hostname}:8000`,
  headers: {
    'Content-Type': 'application/json',
  },
});

// INTERCEPTEUR (Le "Douanier")
// Avant chaque requête, on regarde si on a un token et on l'ajoute
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('access_token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

// Réponse : sur 401 (token expiré / invalide), on purge le localStorage
// et on renvoie l'utilisateur sur /login — évite l'écran "Could not
// validate credentials" qui laisse l'utilisateur coincé.
api.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401) {
      const onPublicPage = ['/login', '/signup', '/forgot-password', '/verify-email']
        .some((p) => window.location.pathname.startsWith(p));
      if (!onPublicPage) {
        localStorage.removeItem('access_token');
        const next = encodeURIComponent(window.location.pathname + window.location.search);
        window.location.assign(`/login?session=expired&next=${next}`);
      }
    }
    return Promise.reject(error);
  }
);

export default api;
