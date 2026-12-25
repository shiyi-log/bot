export const moduleChangeKey = 'bot:module-change';

// 通知同源其他窗口自行复查。只发送一次性标记，不共享会话、开关或用户数据。
export function notifyModuleChange() {
  try {
    window.localStorage.setItem(moduleChangeKey, crypto.randomUUID());
  } catch {
    // 存储被禁用时仍通过页面恢复和后端鉴权核对。
  }
}
