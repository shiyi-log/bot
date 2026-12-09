import type { PlaywrightTestConfig } from '@playwright/test';

import { devices } from '@playwright/test';

/**
 * 从文件读取环境变量。
 * https://github.com/motdotla/dotenv
 */
// require('dotenv').config();

/**
 * 测试配置详见 https://playwright.dev/docs/test-configuration
 */
const config: PlaywrightTestConfig = {
  expect: {
    /**
     * expect() 等待条件满足的最长时间。
     * 例如 `await expect(locator).toHaveText();`。
     */
    timeout: 5000,
  },
  /* 如果源码中误留了 test.only，CI 构建会失败。 */
  forbidOnly: !!process.env.CI,
  /* 用于保存截图、录像和跟踪记录等测试产物的目录。 */
  outputDir: 'node_modules/.e2e/test-results/',
  /* 为主流浏览器配置测试项目 */
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
      },
    },
    // {
    //   name: 'firefox',
    //   use: {
    //     ...devices['Desktop Firefox'],
    //   },
    // },
    // {
    //   name: 'webkit',
    //   use: {
    //     ...devices['Desktop Safari'],
    //   },
    // },

    /* 使用移动设备视口进行测试。 */
    // {
    //   name: 'Mobile Chrome',
    //   use: {
    //     ...devices['Pixel 5'],
    //   },
    // },
    // {
    //   name: 'Mobile Safari',
    //   use: {
    //     ...devices['iPhone 12'],
    //   },
    // },

    /* 使用各品牌浏览器进行测试。 */
    // {
    //   name: 'Microsoft Edge',
    //   use: {
    //     channel: 'msedge',
    //   },
    // },
    // {
    //   name: 'Google Chrome',
    //   use: {
    //     channel: 'chrome',
    //   },
    // },
  ],
  /* 使用的测试报告器，详见 https://playwright.dev/docs/test-reporters */
  reporter: [
    ['list'],
    ['html', { outputFolder: 'node_modules/.e2e/test-results' }],
  ],
  /* 仅在 CI 中重试 */
  retries: process.env.CI ? 2 : 0,
  testDir: './__tests__/e2e',
  /* 单个测试的最长运行时间。 */
  timeout: 30 * 1000,
  /* 以下所有测试项目的共享设置，详见 https://playwright.dev/docs/api/class-testoptions */
  use: {
    /* `click()` 等单次操作的最长等待时间，默认值为 0（不限时）。 */
    actionTimeout: 0,
    /* `await page.goto('/')` 等操作使用的基础 URL。 */
    baseURL: 'http://localhost:5555',
    /* 仅在 CI 中以无头模式运行测试 */
    headless: !!process.env.CI,
    /* 重试失败测试时收集跟踪记录，详见 https://playwright.dev/docs/trace-viewer */
    trace: 'retain-on-failure',
  },

  /* 运行测试前启动本地开发服务器 */
  webServer: {
    command: process.env.CI ? 'pnpm preview --port 5555' : 'pnpm dev',
    port: 5555,
    reuseExistingServer: !process.env.CI,
  },

  /* 在 CI 中禁用并行测试。 */
  workers: process.env.CI ? 1 : undefined,
};

export default config;
