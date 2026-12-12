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
          '/api': {
            // 保留浏览器访问前端时的 Host，供 Django 校验同源请求。
            changeOrigin: false,
            target: backendTarget,
            ws: true,
          },
          '/admin/botcore/': { changeOrigin: false, target: backendTarget },
          '/admin/jsi18n/': { changeOrigin: false, target: backendTarget },
          '/admin/login/': { changeOrigin: false, target: backendTarget },
          '/admin/logout/': { changeOrigin: false, target: backendTarget },
          '/static/admin/': { changeOrigin: false, target: backendTarget },
        },
        strictPort: true,
      },
    },
  };
});
