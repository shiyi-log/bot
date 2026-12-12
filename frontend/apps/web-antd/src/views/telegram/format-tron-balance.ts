const amountFormat = new Intl.NumberFormat('zh-CN');
const sunPerUnit = 1_000_000;

export function formatTronBalance(balanceSun: number | undefined): string {
  if (balanceSun === undefined) return '—';
  if (!Number.isSafeInteger(balanceSun)) return '超出显示精度';

  const amount = Math.abs(balanceSun);
  const remainder = amount % sunPerUnit;
  const fraction = String(remainder).padStart(6, '0').replace(/0+$/, '');
  const sign = balanceSun < 0 ? '-' : '';
  const whole = amountFormat.format((amount - remainder) / sunPerUnit);
  return fraction ? `${sign}${whole}.${fraction}` : `${sign}${whole}`;
}
