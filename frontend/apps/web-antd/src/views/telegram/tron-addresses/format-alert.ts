import type {
  TronAlert,
  TronAlertChange,
  TronAlertType,
  TronFreezeBalances,
} from '#/api/tron';

import dayjs from 'dayjs';

const labels = new Map(
  Object.entries({
    active: '活跃权限',
    active_permission: '活跃权限',
    active_permissions: '活跃权限',
    actives: '活跃权限',
    address: '签名地址',
    asset_net_limit: '资产带宽上限',
    asset_net_used: '已用资产带宽',
    bandwidth_available: '可用带宽',
    contract_address: '合约地址',
    energy_available: '可用能量',
    energy_limit: '能量上限',
    energy_used: '已用能量',
    free_net_limit: '免费带宽上限',
    free_net_used: '已用免费带宽',
    from_address: '转出地址',
    id: '权限编号',
    keys: '签名人',
    net_limit: '质押带宽上限',
    net_used: '已用质押带宽',
    operations: '操作范围',
    owner: '所有者权限',
    owner_address: '授权方地址',
    owner_permission: '所有者权限',
    parent_id: '上级权限编号',
    permission_name: '权限名称',
    spender_address: '被授权地址',
    threshold: '阈值',
    to_address: '收款地址',
    token_id: '代币编号',
    tron_power_limit: '投票权上限',
    tron_power_used: '已用投票权',
    type: '权限类型',
    weight: '权重',
    witness: '见证人权限',
    witness_permission: '见证人权限',
  }),
);

const permissionTypes = new Map(
  Object.entries({
    0: '所有者',
    1: '见证人',
    2: '活跃',
    active: '活跃',
    owner: '所有者',
    witness: '见证人',
  }),
);
const resourceNumbers = new Intl.NumberFormat('zh-CN');
const primaryResources = [
  'energy_available',
  'bandwidth_available',
  'energy_limit',
  'energy_used',
  'net_limit',
  'net_used',
];

function formatField(key: string, value: unknown, type: TronAlertType): string {
  let label = labels.get(key) ?? key;
  if (key === 'amount_raw') {
    label =
      type === 'trc10_transfer'
        ? '转账数量（原始单位）'
        : '授权额度（原始单位）';
  }

  if (value && typeof value === 'object') {
    const lines = Array.isArray(value)
      ? value.map((item, index) =>
          formatField(`第 ${index + 1} 项`, item, type),
        )
      : Object.entries(value).map(([name, item]) =>
          formatField(name, item, type),
        );
    if (lines.length === 0) return `${label}：无`;
    return `${label}\n${lines.join('\n').replaceAll(/^/gmu, '  ')}`;
  }
  if (value === null || value === undefined || value === '') {
    return `${label}：未记录`;
  }

  // 交易数量、授权额度和标识符保持原始字符串，避免大整数精度损失。
  let text = String(value);
  if (key === 'permission_name' && typeof value === 'string') {
    // 将名称中的换行显示为转义字符，避免与真实权限字段混淆。
    text = JSON.stringify(value)
      .slice(1, -1)
      .replaceAll('\u2028', String.raw`\u2028`)
      .replaceAll('\u2029', String.raw`\u2029`);
  } else if (key === 'type') {
    text = permissionTypes.get(text.toLowerCase()) ?? text;
  } else if (type === 'resource_changed' && typeof value === 'number') {
    text = Number.isSafeInteger(value)
      ? resourceNumbers.format(value)
      : '超出显示精度';
  }
  return `${label}：${text}`;
}

function freezeAmount(raw?: string) {
  if (typeof raw !== 'string' || !/^\d{1,78}$/u.test(raw)) return '未读取';
  // 最小单位可能超过安全整数范围，先拆分六位小数再分组显示整数。
  const digits = raw.padStart(7, '0');
  const whole = resourceNumbers.format(BigInt(digits.slice(0, -6)));
  const fraction = digits.slice(-6).replace(/0+$/u, '');
  return fraction ? `${whole}.${fraction}` : whole;
}

function freezeSnapshot(fields: string[], balances?: TronFreezeBalances) {
  if (balances) {
    const sampledAt = dayjs(balances.sampled_at);
    fields.push(
      `USDT 余额：${freezeAmount(balances.usdt_sun)}`,
      `TRX 余额：${freezeAmount(balances.trx_sun)}`,
    );
    if (balances.sampled_at && sampledAt.isValid()) {
      fields.push(`余额采样时间：${sampledAt.format('YYYY-MM-DD HH:mm:ss')}`);
    }
  }
  return { after: fields.join('\n'), before: '无需对比', expandable: false };
}

export function formatAlertSnapshots(
  alert: Pick<TronAlert, 'previous_value'> &
    TronAlertChange & { tx_id?: string },
  expanded: boolean,
) {
  const type = alert.alert_type;
  if (type === 'usdt_freeze_proposed' || type === 'usdt_frozen') {
    const detail = alert.current_value;
    const fields = [
      `目标地址：${detail.target_address}`,
      `USDT 合约地址：${detail.contract_address}`,
      `管理员多签地址：${detail.multisig_address || '未记录'}`,
      `提案编号：${detail.proposal_id || '未记录'}`,
    ];
    if (type === 'usdt_frozen' && detail.submission_tx_id) {
      fields.push(
        detail.submission_tx_id === alert.tx_id
          ? '提案在同一笔交易中提交并执行'
          : `提案提交交易 ID：${detail.submission_tx_id}`,
      );
    }
    return freezeSnapshot(fields, detail.balances);
  }
  if (
    type === 'usdt_freeze_pending' ||
    type === 'usdt_freeze_sentinel' ||
    type === 'usdt_frozen_sentinel'
  ) {
    const status = {
      usdt_freeze_pending: '待打包的冻结提案，尚未上链',
      usdt_freeze_sentinel: 'TRONSentinel 发布冻结预警，待链上核实',
      usdt_frozen_sentinel: 'TRONSentinel 报告已冻结，待链上核实',
    };
    return freezeSnapshot(
      [`目标地址：${alert.current_value.target_address}`, status[type]],
      alert.current_value.balances,
    );
  }
  const after: Record<string, unknown> = alert.current_value ?? {};
  const before = alert.previous_value ?? {};
  const resource = type === 'resource_changed';
  const keys = new Set([
    ...(resource ? primaryResources : []),
    ...Object.keys(before),
    ...Object.keys(after),
  ]);
  const previous: string[] = [];
  const current: string[] = [];
  let expandable = false;
  for (const key of keys) {
    const oldText = Object.hasOwn(before, key)
      ? formatField(key, before[key], type)
      : '';
    const newText = Object.hasOwn(after, key)
      ? formatField(key, after[key], type)
      : '';
    // 同时折叠两列中未变化的次要资源，所有发生变化的项目始终可见。
    if (
      resource &&
      !primaryResources.includes(key) &&
      oldText === newText &&
      previous.length > 0 &&
      current.length > 0
    ) {
      expandable = true;
      if (!expanded) continue;
    }
    if (oldText) previous.push(oldText);
    if (newText) current.push(newText);
  }
  return {
    after: current.join('\n') || '暂无快照',
    before:
      previous.join('\n') ||
      (type === 'trc10_transfer' ? '无需对比' : '暂无快照'),
    expandable,
  };
}
