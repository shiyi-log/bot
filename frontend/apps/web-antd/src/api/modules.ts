import { notifyModuleChange } from '#/store/module-change';

import { requestBotApi } from './bot-api-error';

export interface ModuleState {
  blocking_reason?: null | {
    code: string;
    message: string;
    requires?: string[];
  };
  description: string;
  effective: boolean;
  enabled: boolean;
  group: string;
  key: string;
  label: string;
  legacy_enabled?: boolean | null;
  requires: string[];
  state?: 'core' | 'disabled' | 'enabled' | 'waiting_dependency';
  switchable?: boolean;
  version: number;
}

interface ModuleList {
  modules: ModuleState[];
}

// 兼容旧接口缺少 switchable 的响应，不能再次渲染基础能力的关闭入口。
const coreKeys = new Set([
  'buttons',
  'directory',
  'logs',
  'releases',
  'settings',
]);

export function isCore(item: ModuleState) {
  return (
    item.switchable === false || item.state === 'core' || coreKeys.has(item.key)
  );
}

export function disabledAfterUpdate(
  previous: string[],
  modules: ModuleState[],
) {
  const keys = new Set(modules.map((item) => item.key));
  return [
    ...previous.filter((key) => !keys.has(key)),
    ...modules
      .filter((item) => !isCore(item) && !item.effective)
      .map((item) => item.key),
  ];
}

function validKey(key: string) {
  return typeof key === 'string' && /^[a-z][a-z0-9_]*$/u.test(key);
}

function validRow(row: ModuleState) {
  if (
    !validKey(row?.key) ||
    typeof row.label !== 'string' ||
    !row.label.trim() ||
    typeof row.group !== 'string' ||
    typeof row.description !== 'string' ||
    typeof row.enabled !== 'boolean' ||
    typeof row.effective !== 'boolean' ||
    (!row.enabled && row.effective) ||
    !Number.isSafeInteger(row.version) ||
    row.version < 0 ||
    !Array.isArray(row.requires) ||
    !row.requires.every((key) => validKey(key)) ||
    (row.switchable !== undefined && typeof row.switchable !== 'boolean') ||
    (row.legacy_enabled !== undefined &&
      row.legacy_enabled !== null &&
      typeof row.legacy_enabled !== 'boolean')
  )
    return false;
  const reason = row.blocking_reason;
  if (
    reason !== undefined &&
    reason !== null &&
    (row.effective ||
      !validKey(reason.code) ||
      typeof reason.message !== 'string' ||
      !reason.message.trim() ||
      (reason.requires !== undefined &&
        (!Array.isArray(reason.requires) ||
          !reason.requires.every((key) => validKey(key)))))
  )
    return false;
  if (row.state === undefined) return true;
  if (isCore(row))
    return row.state === 'core' && row.effective && row.switchable !== true;
  if (!row.enabled) return row.state === 'disabled';
  return row.state === (row.effective ? 'enabled' : 'waiting_dependency');
}

function checked(data: ModuleList) {
  if (
    !Array.isArray(data?.modules) ||
    data.modules.length === 0 ||
    !data.modules.every((item) => validRow(item))
  ) {
    throw new Error('模块状态响应不完整');
  }
  const rows = new Map(
    data.modules.map((item: ModuleState) => [item.key, item]),
  );
  if (
    rows.size !== data.modules.length ||
    data.modules.some((item: ModuleState) =>
      item.requires.some(
        (key) =>
          !rows.has(key) || (item.effective && !rows.get(key)?.effective),
      ),
    )
  )
    throw new Error('模块或依赖状态不一致');
  return data;
}

export function getModulesApi() {
  return requestBotApi<ModuleList>('/modules/').then(checked);
}

export async function setModuleApi({
  enabled,
  key,
  version,
}: Pick<ModuleState, 'enabled' | 'key' | 'version'>) {
  const result = await requestBotApi<ModuleList>(
    `/modules/${encodeURIComponent(key)}/`,
    { data: { enabled: !enabled, version }, method: 'PATCH' },
  )
    .then(checked)
    .finally(notifyModuleChange);
  const saved = result.modules.find((row) => row.key === key);
  if (!saved || saved.enabled !== !enabled || saved.version !== version + 1) {
    throw new Error('模块保存回执与请求不一致');
  }
  return result;
}
