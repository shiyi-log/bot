import type { RechargeNotice } from '#/api/commerce-recharges';

export function noticeLabel(notice: null | RechargeNotice) {
  if (!notice) return '—';
  if (notice.status === 'sent') return '已发送';
  if (notice.status === 'sending') return '发送中';
  return notice.attempts ? '等待重试' : '待发送';
}
