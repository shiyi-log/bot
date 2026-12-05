import { defineConfig } from '@vben/vite-config';

export default defineConfig(async () => {
  return {
    application: {},
    vite: {
      server: {
        proxy: {
          '/api': {
            changeOrigin: true,
            target: process.env.BOT_DEV_BACKEND_URL || 'http://127.0.0.1:2001',
            ws: true,
          },
        },
        strictPort: true,
      },
    },
  };
});
