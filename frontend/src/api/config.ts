// Shared config server URL — used by settings, session, and task stores
// Uses the current page hostname so it works on any domain (localhost, Nosana, Docker, etc.)
// Dev-only: Vite proxies config-server routes to :3001. A built/preview
// deployment needs an equivalent reverse proxy before it is supported.
export const CONFIG_SERVER = '';
