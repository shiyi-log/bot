/**
 * 节点位于表单中时返回该表单，否则返回节点的父节点。
 * 未提供节点或找不到父节点时，返回 document.body。
 */
export function getPopupContainer(node?: HTMLElement): HTMLElement {
  return (
    node?.closest('form') ?? (node?.parentNode as HTMLElement) ?? document.body
  );
}
