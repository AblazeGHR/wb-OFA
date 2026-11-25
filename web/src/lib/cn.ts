/** 极简 className 拼接，避免为一个小工具引入依赖。 */
export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(' ')
}
