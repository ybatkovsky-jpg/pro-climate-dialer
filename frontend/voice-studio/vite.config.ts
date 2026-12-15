import { defineConfig } from 'vite';
export default defineConfig({
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    proxy: { '/studio/api/v1': { target: 'http://127.0.0.1:8081', changeOrigin: false } },
  },
});
