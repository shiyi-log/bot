// Django 版本可只差一微秒，Date.parse 单独比较会把两次保存当成同一版本。
function parseVersion(value: string) {
  const parts =
    /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/u.exec(
      value,
    );
  if (!parts) return;
  const time = Date.parse(`${parts[1]}${parts[3]}`);
  if (!Number.isFinite(time)) return;
  return { time, fraction: (parts[2] ?? '').padEnd(6, '0') };
}

export function validBotVersion(value: string, previous?: string) {
  const next = parseVersion(value);
  if (!next) return false;
  if (previous === undefined) return true;
  const prior = parseVersion(previous);
  return (
    !!prior &&
    (next.time > prior.time ||
      (next.time === prior.time && next.fraction > prior.fraction))
  );
}
