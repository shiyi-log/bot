import { shallowReactive } from 'vue';

// 同标签页内卸载弹窗不会取消已经送出的 POST。旧请求结束前不开放核对或清理。
const inFlight = shallowReactive(new Set<string>());

export function pendingCdk(
  operator: string | undefined,
  bot: number,
  telegramBotId: null | string,
  product?: number,
) {
  const actor =
    operator === undefined ? 'local' : 'user-' + encodeURIComponent(operator);
  const channel = product === undefined ? 'recharge' : 'product-' + product;
  const key = `bot:cdk:pending:v1:${actor}:${bot}:${telegramBotId}:${channel}`;

  // null 是没有待核查批次，undefined 是无法可靠判断。非法存储值不得进入查询串。
  function read() {
    try {
      const id = sessionStorage.getItem(key);
      return id === null ||
        /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/iu.test(id)
        ? id
        : undefined;
    } catch {
      return undefined;
    }
  }

  function reserve(id: string, retry: boolean) {
    if (inFlight.has(key) || read() !== (retry ? id : null)) return false;
    try {
      if (!retry) sessionStorage.setItem(key, id);
      if (read() !== id) return false;
      inFlight.add(key);
      return true;
    } catch {
      return false;
    }
  }

  function clear(id: string) {
    // 迟到的完成或确认操作不能删除另一批的编号。
    if (read() !== id) return false;
    try {
      sessionStorage.removeItem(key);
      return read() === null;
    } catch {
      return false;
    }
  }

  return {
    read,
    reserve,
    clear,
    busy: () => inFlight.has(key),
    finish: () => inFlight.delete(key),
  };
}
