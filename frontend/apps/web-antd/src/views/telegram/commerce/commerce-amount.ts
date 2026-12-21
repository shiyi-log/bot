export function isCommerceAmount(value: string, allowZero = false) {
  if (
    !/^\d{1,13}(?:\.\d{1,6})?$/.test(value) ||
    (!allowZero && !/[1-9]/.test(value))
  ) {
    return false;
  }
  // 对齐最小单位后按等长字符串比较，避免大额价格经过浮点数丢失精度。
  const [whole = '', fraction = ''] = value.split('.');
  return (
    whole.padStart(13, '0') + fraction.padEnd(6, '0') <= '9223372036854775807'
  );
}
