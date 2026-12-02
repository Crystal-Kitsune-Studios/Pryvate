import { defineConfig, loadEnv } from 'vite';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  let project;
  try { project = new URL(env.VITE_SUPABASE_URL); } catch { throw new Error('Set VITE_SUPABASE_URL in .env.'); }
  if (project.protocol !== 'https:' || !project.hostname.endsWith('.supabase.co') || project.username || project.password || project.port || project.pathname !== '/' || project.search || project.hash) {
    throw new Error('VITE_SUPABASE_URL must be an HTTPS Supabase project URL.');
  }
  const key = env.VITE_SUPABASE_PUBLISHABLE_KEY || '';
  let legacyAnon = false;
  if (key.startsWith('ey')) {
    try { legacyAnon = JSON.parse(Buffer.from(key.split('.')[1], 'base64url').toString()).role === 'anon'; } catch { /* Invalid key. */ }
  }
  if (!key.startsWith('sb_publishable_') && !legacyAnon) {
    throw new Error('Set a publishable or legacy anon key, never a secret or service-role key.');
  }
  return process.env.PIP_DEV_PROXY === '1' ? {
    server: {
      proxy: {
        '/api': {
          target: 'http://127.0.0.1:8766',
          configure(proxy) {
            proxy.on('proxyReq', request => request.setHeader('Origin', 'https://app.pryvate.me'));
          }
        }
      }
    }
  } : {};
});
