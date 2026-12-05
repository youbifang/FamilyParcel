/**
 * 轻量级模糊搜索：
 * 1. 直接包含（"弘扬" 命中 "弘扬小区菜鸟驿站"）
 * 2. 多关键词任意顺序命中（"弘扬 菜鸟" 命中 "菜鸟驿站(弘扬店)"）
 * 3. 非连续字符顺序命中（"弘菜" 命中 "弘扬小区菜鸟驿站"）
 * 匹配前统一做 NFKC 归一化并忽略空格、标点，避免全角/半角或分隔符差异。
 */
const SEPARATOR = /[\s\u3000\p{P}\p{S}]+/u

export function fuzzyNormalize(value: unknown): string {
  return String(value ?? '').normalize('NFKC').toLowerCase().replace(SEPARATOR, '')
}

function isSubsequence(needle: string, haystack: string): boolean {
  let i = 0
  for (const ch of haystack) {
    if (ch === needle[i]) i += 1
    if (i === needle.length) return true
  }
  return false
}

export function fuzzyMatch(query: unknown, ...fields: unknown[]): boolean {
  const q = fuzzyNormalize(query)
  if (!q) return true

  const values = fields.map(fuzzyNormalize).filter(Boolean)
  if (!values.length) return false
  if (values.some(v => v.includes(q))) return true

  const tokens = String(query ?? '')
    .normalize('NFKC')
    .toLowerCase()
    .split(SEPARATOR)
    .map(t => fuzzyNormalize(t))
    .filter(Boolean)
  if (tokens.length > 1 && tokens.every(t => values.some(v => v.includes(t)))) return true

  if (q.length < 2) return false
  return isSubsequence(q, values.join(''))
}

export function fuzzyFields(query: unknown, fields: Record<string, unknown>): boolean {
  return fuzzyMatch(query, ...Object.values(fields))
}
