import { expect, it } from 'vitest';

import { formatAlertSnapshots } from './format-alert';

it('完整展示资源指标和资产编号，收起时保留次要指标的变动', () => {
  const before = {
    asset_net_limit: { '1000011': 12_345 },
    asset_net_used: { '1000011': 32 },
    bandwidth_available: 1499,
    energy_available: 880,
    energy_limit: 1000,
    energy_used: 120,
    free_net_limit: 600,
    free_net_used: 1,
    net_limit: 1000,
    net_used: 100,
    tron_power_limit: 8,
    tron_power_used: 3,
  };
  const alert = {
    alert_type: 'resource_changed',
    current_value: {
      ...before,
      asset_net_used: { '1000011': 33 },
      tron_power_used: 4,
    },
    previous_value: before,
  } as const;
  const summary = formatAlertSnapshots(alert, false);
  expect(summary.expandable).toBe(true);
  expect(summary.before).toContain('已用投票权：3');
  expect(summary.after).toContain('已用投票权：4');
  expect(summary.after).toContain('1000011：33');
  expect(summary.before).not.toContain('免费带宽上限');
  const full = formatAlertSnapshots(alert, true);
  for (const label of [
    '可用能量',
    '能量上限',
    '已用能量',
    '可用带宽',
    '质押带宽上限',
    '已用质押带宽',
    '免费带宽上限',
    '已用免费带宽',
    '投票权上限',
    '已用投票权',
    '资产带宽上限',
    '已用资产带宽',
  ]) {
    expect(full.before).toContain(label);
    expect(full.after).toContain(label);
  }
  expect(full.after).toContain('1000011：12,345');
  expect(full.after).not.toMatch(/[_{}]/u);
});

it('新增或移除主要资源时，折叠明细仍保留两侧唯一的共有指标', () => {
  const short = { free_net_limit: 600 };
  const full = { ...short, energy_used: 1 };
  for (const [previous, current] of [
    [short, full],
    [full, short],
  ] as const) {
    const result = formatAlertSnapshots(
      {
        alert_type: 'resource_changed',
        previous_value: previous,
        current_value: current,
      },
      false,
    );
    expect(result.before).toContain('免费带宽上限：600');
    expect(result.after).toContain('免费带宽上限：600');
  }
});

it('权限名中的换行以转义形式显示，真实阈值单独成行', () => {
  const result = formatAlertSnapshots(
    {
      alert_type: 'permission_changed',
      previous_value: {},
      current_value: {
        owner_permission: { permission_name: 'MyRole\n阈值：1', threshold: 3 },
      },
    },
    false,
  );
  expect(result.after.split('\n')).toEqual([
    '所有者权限',
    String.raw`  权限名称：MyRole\n阈值：1`,
    '  阈值：3',
  ]);
});

it('按层次翻译权限和签名人，保留自定义权限名称、操作范围及签名地址', () => {
  const { before, after } = formatAlertSnapshots(
    {
      alert_type: 'permission_changed',
      previous_value: { active: { threshold: 2 } },
      current_value: {
        owner_permission: { type: 'Owner', threshold: 1 },
        witness_permission: { type: 1 },
        active_permissions: [
          {
            id: 2,
            type: 'Active',
            permission_name: 'MyRole',
            parent_id: 0,
            operations: 'aabb',
            keys: [{ address: 'TTest', weight: 3 }],
          },
        ],
      },
    },
    false,
  );
  expect(before).toContain('活跃权限');
  expect(before).toContain('阈值：2');
  for (const value of [
    '所有者权限',
    '权限类型：所有者',
    '权限类型：见证人',
    '权限类型：活跃',
    '权限名称：MyRole',
    '操作范围：aabb',
    '签名地址：TTest',
    '权重：3',
  ]) {
    expect(after).toContain(value);
  }
  expect(after).not.toMatch(/[_{}[\]]/u);
});

it('权限类型翻译为中文，保留自定义权限名称的原文和大小写变化', () => {
  const { before, after } = formatAlertSnapshots(
    {
      alert_type: 'permission_changed',
      previous_value: {
        owner_permission: { type: 'Owner', permission_name: 'Active' },
      },
      current_value: {
        owner_permission: { type: 'Owner', permission_name: 'ACTIVE' },
      },
    },
    false,
  );
  expect(before).toContain('权限类型：所有者');
  expect(after).toContain('权限类型：所有者');
  expect(before).toContain('权限名称：Active');
  expect(after).toContain('权限名称：ACTIVE');
});

it('授权取消保留完整原始额度、零值和三个地址', () => {
  const amount = ((1n << 256n) - 1n).toString();
  const owner = {
    owner_address: 'TFrom',
    contract_address: 'TContract',
    spender_address: 'TTo',
  };
  const { before, after } = formatAlertSnapshots(
    {
      alert_type: 'authorization_changed',
      previous_value: { ...owner, amount_raw: amount },
      current_value: { ...owner, amount_raw: '0' },
    },
    false,
  );
  expect(before).toContain(amount);
  expect(after).toContain('授权额度（原始单位）：0');
  expect(after).toContain('授权方地址：TFrom');
  expect(after).toContain('合约地址：TContract');
  expect(after).toContain('被授权地址：TTo');
});

it('USDT 提案提交时直接执行，保留零号提案且不重复展示同一笔交易', () => {
  const tx = 'ab'.repeat(32);
  const result = formatAlertSnapshots(
    {
      alert_type: 'usdt_frozen',
      tx_id: tx,
      previous_value: {},
      current_value: {
        contract_address: 'TUsdt',
        multisig_address: 'TAdmin',
        proposal_id: '0',
        submission_tx_id: tx,
        target_address: 'TTarget',
      },
    },
    false,
  );
  expect(result.before).toBe('无需对比');
  expect(result.after).toContain('提案编号：0');
  expect(result.after).toContain('提案在同一笔交易中提交并执行');
  expect(result.after).not.toContain(tx);
});

it('链上提案与执行记录显示精确的双币余额，保留零值并兼容旧记录', () => {
  const detail = {
    contract_address: 'TUsdt',
    multisig_address: 'TAdmin',
    proposal_id: '1',
    submission_tx_id: null,
    target_address: 'TTarget',
  };
  for (const type of ['usdt_freeze_proposed', 'usdt_frozen'] as const) {
    const alert = {
      alert_type: type,
      current_value: detail,
      previous_value: {},
    };
    expect(formatAlertSnapshots(alert, false).after).not.toContain('余额');
    const balances = {
      sampled_at: '2026-12-17T12:34:56',
      trx_sun: '0',
      usdt_sun: '9007199254740993123456',
    };
    const snapshot = formatAlertSnapshots(
      { ...alert, current_value: { ...detail, balances } },
      false,
    );
    expect(snapshot.after).toContain('USDT 余额：9,007,199,254,740,993.123456');
    expect(snapshot.after).toContain('TRX 余额：0');
    expect(snapshot.after).toContain('余额采样时间：2026-12-17 12:34:56');
  }
});

it('未核实的信号区分来源，余额缺失时仍显示另一项的最小单位', () => {
  for (const [type, status] of [
    ['usdt_freeze_pending', '待打包的冻结提案，尚未上链'],
    ['usdt_freeze_sentinel', 'TRONSentinel 发布冻结预警，待链上核实'],
    ['usdt_frozen_sentinel', 'TRONSentinel 报告已冻结，待链上核实'],
  ] as const) {
    const snapshot = formatAlertSnapshots(
      {
        alert_type: type,
        current_value: {
          balances: { sampled_at: 'invalid', trx_sun: '1' },
          expires_at: '2026-12-17T12:39:56',
          observed_at: '2026-12-17T12:34:56',
          target_address: 'TTarget',
        },
        previous_value: {},
      },
      false,
    );
    expect(snapshot.before).toBe('无需对比');
    expect(snapshot.after).toContain('目标地址：TTarget');
    expect(snapshot.after).toContain(status);
    expect(snapshot.after).toContain('USDT 余额：未读取');
    expect(snapshot.after).toContain('TRX 余额：0.000001');
    expect(snapshot.after).not.toMatch(/Invalid Date|提案编号|_sun/u);
  }
});
