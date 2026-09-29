// @ts-ignore
import { defineConfig } from 'vite';
import { fileURLToPath, URL } from 'node:url';
// @ts-ignore
import react from '@vitejs/plugin-react';
// @ts-ignore
import tailwindcss from '@tailwindcss/vite';

// @ts-ignore
export default defineConfig({
  // Served at https://console-crm.stage.buildyn.com/image-analysis — the bundle
  // shares the console's S3 bucket and CloudFront distribution under that
  // prefix, so every asset URL has to carry it. Must stay in step with `path` in
  // the react-image-analysis entry of the pipeline library's
  // frontend_deploy_config.json, and with the CloudFront behaviour for it.
  // Same base in dev, so local matches deployed: http://localhost:5173/image-analysis/
  base: '/image-analysis/',
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      // Approvals: if a dedicated workflow gateway is provided, hit it directly (it serves
      // the /buildyn-workflow context path). Otherwise route through the console API —
      // node-buildyn-crm's approval-proxy forwards to the workflow service and handles the
      // path quirks — so a plain workflow host (…/v1/approvals at root) still works.
      '/console-api/v1/approvals':
        process.env.VITE_WORKFLOW_SERVICE_URL || process.env.WORKFLOW_SERVICE_URL
          ? {
              target: process.env.VITE_WORKFLOW_SERVICE_URL || process.env.WORKFLOW_SERVICE_URL,
              changeOrigin: true,
              rewrite: (path) => path.replace(/^\/console-api/, '/buildyn-workflow'),
            }
          : {
              target: process.env.VITE_CONSOLE_API_URL || process.env.CONSOLE_API_URL || 'http://127.0.0.1:4000',
              changeOrigin: true,
            },
      '/console-api': {
        target: process.env.VITE_CONSOLE_API_URL || process.env.CONSOLE_API_URL || 'http://127.0.0.1:4000',
        changeOrigin: true,
      },
      '/fraud-api': {
        target: process.env.VITE_FRAUD_API_PROXY_TARGET || 'http://127.0.0.1:8000',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/fraud-api/, ''),
      },
    },
  },
});
