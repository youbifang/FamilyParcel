// 与前台一样，后台构建产物由 API 后端统一托管，默认同源。
export const API_BASE =
  (import.meta.env.VITE_API_BASE as string | undefined) || ''

export const FRONTEND_URL =
  (import.meta.env.VITE_FRONTEND_URL as string | undefined) || '/'

export type ApiErrorShape = Error & {
  status?: number
  needLogin?: boolean
  permission?: boolean
  code?: string
  hint?: string
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')

  const res = await fetch(API_BASE + path, {
    ...init,
    headers,
    credentials: 'include',
  })

  let data: any = null
  try { data = await res.json() } catch { /* 非 JSON 响应 */ }

  if (!res.ok) {
    const err = new Error(data?.error || data?.message || `HTTP ${res.status}`) as ApiErrorShape
    err.status = res.status
    err.needLogin = !!data?.need_login
    err.hint = data?.hint || ''
    err.code = data?.code || ''
    if (err.needLogin) window.dispatchEvent(new CustomEvent('fp:need-login'))
    if (res.status === 403) {
      err.permission = true
      window.dispatchEvent(new CustomEvent('fp:permission-denied', {
        detail: { message: err.message, hint: err.hint, path },
      }))
    }
    throw err
  }
  return data as T
}

export function post<T = any>(path: string, body?: unknown) {
  return api<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
}

export function fmtTime(value?: string | null) {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export const PLATFORM_LABEL: Record<string, string> = {
  taobao: '淘宝', pdd: '拼多多', jd: '京东',
}
export const platformName = (p?: string | null) => (p ? PLATFORM_LABEL[p] || p : '—')
