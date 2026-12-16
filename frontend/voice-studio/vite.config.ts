import { defineConfig } from 'vite';
import { fileURLToPath } from 'node:url';

// Local development and preview only. A future deployment must reproduce
// the document policy at its serving boundary; API policy is independent.
const headers = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'X-Frame-Options': 'DENY',
  'Permissions-Policy': 'camera=(), microphone=(self), geolocation=()',
  'Content-Security-Policy': [
    "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
    "connect-src 'self' ws://localhost:5173 ws://127.0.0.1:5173 blob:",
    "img-src 'self' data: blob:", "media-src 'self' blob:",
    "object-src 'none'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'self'",
  ].join('; '),
};
export default defineConfig({
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true, headers,
    fs: {
      strict: true,
      allow: [fileURLToPath(new URL('.', import.meta.url))],
      deny: ['.env', '.env.*', '*.{crt,pem,key,p12,pfx}', '**/.git/**',
             '**/private/**', '**/*.db', '**/*.db-*', '**/*.sqlite', '**/*.sqlite-*',
             '**/*.bak', '**/*.log', '**/b24_tokens.json'],
    },
    proxy: { '/studio/api/v1': { target: 'http://127.0.0.1:8081', changeOrigin: false } },
  },
  preview: { host: '127.0.0.1', headers },
});
