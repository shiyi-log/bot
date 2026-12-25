import type { Plugin } from 'vite';

const REFERENCE_LINE = '@reference "@vben/tailwind-config/theme";\n';

/**
 * 自动向使用 @apply 的 Vue 单文件组件 <style> 块注入 @reference。
 *
 * Tailwind CSS v4 将 Vue 单文件组件中的每个 <style scoped> 块作为
 * 独立的 CSS 模块处理。样式块用 @apply 引入 bg-primary、text-foreground
 * 等自定义主题工具类时，需要通过 @reference 访问 @theme 的定义。
 * 此插件自动注入这条引用，
 * 无需在每个组件中手动添加。
 */
export function viteTailwindReferencePlugin(): Plugin {
  return {
    enforce: 'pre',
    name: 'vite:tailwind-reference',
    transform(code, id) {
      // 仅处理 Vue 单文件组件的样式块
      if (!id.includes('.vue')) {
        return null;
      }
      if (!id.includes('type=style')) {
        return null;
      }
      // 已有 @reference 时跳过
      if (code.includes('@reference')) {
        return null;
      }
      // 仅在样式块使用 @apply 时注入引用
      if (!code.includes('@apply')) {
        return null;
      }
      return {
        code: REFERENCE_LINE + code,
        map: null,
      };
    },
  };
}
