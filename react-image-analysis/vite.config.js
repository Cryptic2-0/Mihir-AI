import { fileURLToPath, URL } from "node:url";

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    port: 5173,
    // Fail rather than quietly moving to 5174. The restart scripts free this
    // port, then wait on it and open a browser at it -- a server that silently
    // picked a different one would leave them waiting on nothing.
    strictPort: true,
  },
});
