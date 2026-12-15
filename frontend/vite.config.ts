import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  build: {
    manifest: true,
    rolldownOptions: { input: { index: "index.html", home: "home.html" } }
  }
});
