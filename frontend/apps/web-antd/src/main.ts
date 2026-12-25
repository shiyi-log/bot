import {
  initPreferences,
  preferences,
  updatePreferences,
} from '@vben/preferences';
import { unmountGlobalLoading } from '@vben/utils';

import consoleMark from './assets/console-mark.png';
import {
  consoleThemeDefaults,
  overridesPreferences,
  preferencesExtension,
} from './preferences';

/**
 * 应用初始化完成之后再进行页面加载渲染
 */
async function initApplication() {
  // name用于指定项目唯一标识
  // 用于区分不同项目的偏好设置以及存储数据的key前缀以及其他一些需要隔离的数据
  const env = import.meta.env.PROD ? 'prod' : 'dev';
  const appVersion = import.meta.env.VITE_APP_VERSION;
  const namespace = `${import.meta.env.VITE_APP_NAMESPACE}-${appVersion}-${env}`;

  // app偏好设置初始化
  await initPreferences({
    extension: preferencesExtension,
    namespace,
    overrides: overridesPreferences,
  });
  // 将旧配色一次性迁移到新配色，同时更新旧版默认的深色模式。
  if (preferences.theme.colorPrimary === 'hsl(88 40% 32%)') {
    updatePreferences({
      theme: {
        ...consoleThemeDefaults,
        mode:
          preferences.theme.mode === 'dark'
            ? consoleThemeDefaults.mode
            : preferences.theme.mode,
      },
    });
  }
  // 应用统一配置入口和品牌标识。已缓存的主题和布局继续采用用户偏好。
  updatePreferences({
    app: { defaultHomePath: '/admin/overview' },
    logo: { source: consoleMark, sourceDark: consoleMark },
    tabbar: {
      maxCount: 5,
      showMore: true,
      wheelable: true,
    },
  });

  // 启动应用并挂载
  // vue应用主要逻辑及视图
  const { bootstrap } = await import('./bootstrap');
  await bootstrap(namespace);

  // 移除并销毁loading
  unmountGlobalLoading();
}

initApplication();
