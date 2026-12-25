export interface PageProps {
  title?: string;
  description?: string;
  contentClass?: string;
  /**
   * 根据content可见高度自适应
   */
  autoContentHeight?: boolean;
  headerClass?: string;
  footerClass?: string;
  /**
   * 启用 autoContentHeight 时用于调整内容区高度的偏移量，单位为像素
   * @default 0
   */
  heightOffset?: number;
}
