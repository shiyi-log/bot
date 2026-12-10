import { defineConfig } from '@vben/vite-config';

export default defineConfig(async () => {
  process.env.VITE_APP_TITLE ||= 'Telegram Bot Console';
  const backendTarget =
    process.env.BOT_DEV_BACKEND_URL || 'http://127.0.0.1:2001';
  return {
    application: {},
    vite: {
      server: {
        proxy: {
          '/api/private-support/': {
            // 保留浏览器访问前端时的 Host，供 Django 校验同源请求。
            changeOrigin: false,
            target: backendTarget,
          },
          '/api': {
            changeOrigin: true,
            target: backendTarget,
            ws: true,
          },
        },
        strictPort: true,
      },
    },
  };
});
