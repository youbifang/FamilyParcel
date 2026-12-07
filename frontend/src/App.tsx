import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent } from 'react'
import Icon from './components/Icon'
import PlatformMark from './components/PlatformMark'
import { LoginVerification } from './components/LoginVerification'
import { ADMIN_URL, API_BASE, api, fmtTime, platformName, post } from './lib/api'
import { fuzzyMatch } from './fuzzy'
import type {
  GroupMember, Invite, JoinRequest, JoinRequests, Me, Note, NotifyPrefs, Parcel,
  BindAccount, User, UserGroup, Version,
} from './types'

type Tab = 'pending' | 'picked' | 'groups' | 'notes' | 'accounts' | 'me'
type SeenKey = 'pending' | 'picked' | 'groups'
type SeenMarks = Partial<Record<SeenKey, number>>
type QrState = { account: string; platform: string; state: string; message: string; url: string; secure: boolean; ts: number; assist?: boolean }
type FormKind = 'cookie' | 'join' | 'invite' | 'personal-invite' | 'requests' | 'create-group' | 'members' | 'message' | 'settings' | 'notify' | 'profile' | 'member' | 'transfer' | 'leave' | 'delete' | 'unbind' | 'manual' | 'location' | 'pickup'
type NotifyChannel = 'bark' | 'email' | 'telegram' | 'wecom' | 'dingtalk' | 'webhook'

const PAGE_SIZE = 8
const NOTE_PAGE_SIZE = 5
const delay = (ms: number) => new Promise(r => setTimeout(r, ms))
const isPending = (p: Parcel) => p.status === 'arrived' || p.status === 'stale'
const roleLabel: Record<string, string> = { admin: '管理员', leader: '组长', user: '成员' }
const statusLabel: Record<string, string> = {
  arrived: '待取', stale: '未同步', picked: '已取', rejected: '拒收',
  transit: '运输中', delivering: '派送中', pendingShipment: '待发货',
}
const manualPlatforms = [
  { id: 'taobao', name: '淘宝' }, { id: 'pdd', name: '拼多多' },
  { id: 'jd', name: '京东' }, { id: 'other', name: '其他' },
  // 暂不启用：快手 / 抖音 / 得物（恢复时解开注释）
  // { id: 'kuaishou', name: '快手' }, { id: 'douyin', name: '抖音' },
  // { id: 'dewu', name: '得物' },
]
const SEEN_STORAGE_PREFIX = 'familyparcel:seen:'

function seenStorageKey(uid?: string) {
  return `${SEEN_STORAGE_PREFIX}${uid || 'anon'}`
}

function readSeenMarks(uid?: string): SeenMarks {
  // 首次访问用当前时间兜底，避免把历史数据全部误标成「新消息」。
  const base: SeenMarks = { pending: Date.now(), picked: Date.now(), groups: Date.now() }
  try {
    const raw = localStorage.getItem(seenStorageKey(uid))
    if (!raw) return base
    const parsed = JSON.parse(raw) as SeenMarks
    const merged: SeenMarks = { ...base }
    ;(['pending', 'picked', 'groups'] as SeenKey[]).forEach(key => {
      const value = Number(parsed?.[key])
      if (Number.isFinite(value) && value > 0) merged[key] = value
    })
    return merged
  } catch { return base }
}

function writeSeenMarks(uid: string | undefined, marks: SeenMarks) {
  try { localStorage.setItem(seenStorageKey(uid), JSON.stringify(marks)) } catch { /* 隐私模式下忽略 */ }
}

function itemTime(value?: string | null) {
  const t = Date.parse(value || '')
  return Number.isFinite(t) ? t : 0
}

const notifyChannels: { id: NotifyChannel; label: string; hint: string; placeholder: string }[] = [
  { id: 'bark', label: 'Bark', hint: 'iOS 推送，填设备 Key 即可；自建服务填服务地址加 Key，不要在地址里写 title/body', placeholder: '设备 Key 或 https://bark.example.com/设备Key' },
  { id: 'email', label: '邮箱', hint: '需要管理员先在后台配置 SMTP', placeholder: 'name@example.com' },
  { id: 'telegram', label: 'Telegram', hint: '格式：机器人 Token|Chat ID（中间用竖线）', placeholder: '123456789:AAxxxxxxxxxxxx|123456789' },
  { id: 'wecom', label: '企业微信机器人', hint: '群机器人 Webhook，带 key 参数', placeholder: 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...' },
  { id: 'dingtalk', label: '钉钉机器人', hint: '群机器人 Webhook，可带 secret 签名', placeholder: 'https://oapi.dingtalk.com/robot/send?access_token=...' },
  { id: 'webhook', label: '自定义 Webhook', hint: 'POST JSON，自行接收提醒内容', placeholder: 'https://example.com/hook' },
]

function packageMatches(p: Parcel, query: string) {
  return fuzzyMatch(query,
    p.pickup_code, p.pickup_code_manual, p.status, statusLabel[p.status || ''], p.goods,
    p.platform, platformName(p.platform), p.tracking, p.courier, p.location, p.station,
    p.owner, p.group_id, p.freshness)
}

function Pager({ page, total, onChange, pageSize = PAGE_SIZE }: {
  page: number; total: number; onChange: (p: number) => void; pageSize?: number
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  if (total <= pageSize) return null
  const nums: number[] = []
  const start = Math.max(1, Math.min(page - 2, pages - 4))
  for (let i = start; i <= Math.min(pages, start + 4); i++) nums.push(i)
  return (
    <div className="flex flex-wrap items-center justify-center gap-1.5 pt-2">
      <button className="btn py-1.5 text-xs" disabled={page <= 1} onClick={() => onChange(page - 1)}>上一页</button>
      {nums.map(n => (
        <button key={n} onClick={() => onChange(n)}
          className={`btn min-w-8 px-2.5 py-1.5 text-xs ${n === page ? 'btn-primary' : ''}`}>{n}</button>
      ))}
      <button className="btn py-1.5 text-xs" disabled={page >= pages} onClick={() => onChange(page + 1)}>下一页</button>
      <span className="ml-1 text-[11px] text-slate-400">{page}/{pages}</span>
    </div>
  )
}
const emptyPrefs: NotifyPrefs = {
  bark: { enabled: false, target: '' }, email: { enabled: false, target: '' },
  telegram: { enabled: false, target: '' }, wecom: { enabled: false, target: '' },
  dingtalk: { enabled: false, target: '' }, webhook: { enabled: false, target: '' },
  overdue_only: true,
}

/** 统一把后端可能返回 0/1 的布尔字段转成真布尔。
 *
 * 后端 SQLite 存的是整数，JSON 出来是 0/1；React 里 `{0 && <X/>}` 会把 0
 * 本身渲染成文本（1 才是正常的「渲染 X」），导致卡片上莫名多出一个 0。
 * 在数据入口处一次性归一，比在每处 JSX 写 !! 更不容易漏。
 */
function normalizeParcels(list: Parcel[]): Parcel[] {
  return list.map(p => ({ ...p, hidden: !!p.hidden }))
}

function freshnessLabel(p: Parcel) {
  if (p.status !== 'arrived' && p.status !== 'stale') return null
  if (p.freshness === 'overdue') return { text: '超时未取', cls: 'bg-rose-50 text-rose-700 ring-rose-100' }
  if (p.freshness === 'aging') return { text: '滞留提醒', cls: 'bg-amber-50 text-amber-700 ring-amber-100' }
  if (p.freshness === 'new') return { text: '刚到', cls: 'bg-emerald-50 text-emerald-700 ring-emerald-100' }
  return null
}

function StatusBadge({ item }: { item: Parcel }) {
  if (item.status === 'arrived') {
    return <span className="badge bg-amber-50 text-amber-700">{item.pick_override === 'arrived' ? '已撤销' : '待取'}</span>
  }
  if (item.status === 'stale') return <span className="badge bg-slate-100 text-slate-500">未同步</span>
  if (item.status === 'picked') return <span className="badge bg-emerald-50 text-emerald-700">已取</span>
  if (item.status === 'rejected') return <span className="badge bg-slate-100 text-slate-500">拒收</span>
  return <span className="badge bg-indigo-50 text-indigo-700">{item.status || '在途'}</span>
}

function EmptyState({ icon, title, hint }: { icon: 'box' | 'check' | 'link' | 'users' | 'message'; title: string; hint: string }) {
  return (
    <div className="empty-art card flex flex-col items-center px-6 py-12 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-white text-indigo-500 shadow-sm ring-1 ring-slate-200">
        <Icon name={icon} className="h-6 w-6" />
      </div>
      <p className="mt-4 text-sm font-medium text-slate-800">{title}</p>
      <p className="mt-1 max-w-sm text-xs leading-relaxed text-slate-500">{hint}</p>
    </div>
  )
}

function AlertDot({ count, tone = 'indigo', title }: {
  count: number; tone?: 'rose' | 'indigo'; title: string
}) {
  if (!count) return null
  return (
    <span title={title} aria-label={title}
      className={`inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-full px-1 text-[10px] font-semibold leading-none text-white shadow-sm ${
        tone === 'rose' ? 'bg-rose-500 ring-1 ring-rose-200' : 'bg-indigo-500 ring-1 ring-indigo-200'
      }`}>
      {count > 99 ? '99+' : count}
    </span>
  )
}

function Avatar({ uid, name, color, size = 'md', className = '' }: {
  uid?: string | null; name?: string; color?: string; size?: 'sm' | 'md' | 'lg'; className?: string
}) {
  const [failed, setFailed] = useState(false)
  const box = size === 'lg' ? 'h-16 w-16 rounded-[22px] text-xl'
    : size === 'sm' ? 'h-8 w-8 rounded-xl text-xs' : 'h-10 w-10 rounded-2xl text-sm'
  const initial = (name || '').trim().slice(0, 1).toUpperCase()
  if (!uid || failed) {
    return (
      <div className={`flex shrink-0 items-center justify-center font-semibold text-white ${box} ${className}`}
        style={{ background: color || '#6366f1' }}>
        {initial || <Icon name="user" className={size === 'lg' ? 'h-7 w-7' : 'h-4 w-4'} />}
      </div>
    )
  }
  return (
    <img src={`${API_BASE}/api/v1/avatar/${encodeURIComponent(uid)}`}
      alt={name || '头像'} onError={() => setFailed(true)}
      className={`shrink-0 object-cover ${box} ${className}`} />
  )
}

function Modal({ title, subtitle, onClose, children, zClass = 'z-50' }: {
  title: string; subtitle?: string; onClose: () => void; children: React.ReactNode; zClass?: string
}) {
  return (
    <div className={`fixed inset-0 ${zClass} flex items-end justify-center bg-slate-950/35 backdrop-blur-[2px] sm:items-center sm:p-4`}
      onClick={onClose}>
      <div className="card rise max-h-[88vh] w-full max-w-lg overflow-y-auto rounded-b-none p-5 sm:rounded-[20px] sm:p-6"
        onClick={e => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <h3 className="text-base font-semibold text-slate-900">{title}</h3>
            {subtitle && <p className="mt-1 text-xs text-slate-500">{subtitle}</p>}
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="关闭"><Icon name="close" className="h-4 w-4" /></button>
        </div>
        <div className="mt-5">{children}</div>
      </div>
    </div>
  )
}

/** 独立表单页：所有「提交类」操作都走这里，不与看板混在一起。 */
function FormPage({ title, subtitle, onClose, children }: {
  title: string; subtitle?: string; onClose: () => void; children: React.ReactNode
}) {
  return (
    <div className="fixed inset-0 z-[70] overflow-y-auto bg-slate-50">
      <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur-xl">
        <div className="mx-auto flex max-w-xl items-center gap-3 px-4 py-3">
          <button className="icon-btn" onClick={onClose} aria-label="返回"><Icon name="arrow" className="h-4 w-4 rotate-180" /></button>
          <div className="min-w-0">
            <h2 className="truncate text-sm font-semibold text-slate-900">{title}</h2>
            {subtitle && <p className="truncate text-[11px] text-slate-500">{subtitle}</p>}
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-xl px-4 py-6 sm:py-10"><div className="card rise p-5 sm:p-7">{children}</div></main>
    </div>
  )
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <label className="label">{label}</label>
      {children}
      {hint && <p className="mt-1.5 text-[11px] leading-relaxed text-slate-400">{hint}</p>}
    </div>
  )
}

type ToastKind = 'success' | 'error' | 'info'
type ToastItem = { id: number; text: string; kind: ToastKind }

function GroupSwitcher({ groups, value, saving, onChange }: {
  groups: { id: string; name: string; member_count?: number }[]
  value: string
  saving: boolean
  onChange: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const current = value ? groups.find(g => g.id === value) : null
  const options = [{ id: '', name: '全部组', member_count: groups.reduce((n, g) => n + (g.member_count || 0), 0) }, ...groups]

  return (
    <div ref={ref} className="relative">
      <button type="button" onClick={() => setOpen(v => !v)} aria-expanded={open} aria-label="切换查看范围"
        className={`top-btn ${
          open ? 'border-slate-900 bg-slate-900 text-white hover:border-slate-800 hover:bg-slate-800' : ''
        }`}>
        <Icon name="layers" className="h-4 w-4 shrink-0 opacity-70" />
        <span className="max-w-[74px] truncate sm:max-w-[110px]">{current?.name || '全部组'}</span>
        {saving
          ? <span className="fp-pulse h-1.5 w-1.5 shrink-0 rounded-full bg-indigo-500" title="同步中" />
          : <svg viewBox="0 0 16 16" className={`h-3 w-3 shrink-0 opacity-50 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} fill="none" stroke="currentColor" strokeWidth="1.8"><path d="m4 6 4 4 4-4" /></svg>}
      </button>
      {open && (
        <div className="fp-pop absolute right-0 z-50 mt-2 w-60 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-[0_18px_48px_rgba(19,26,38,.14)]">
          <div className="px-2.5 pb-1.5 pt-2 text-[10px] font-semibold uppercase tracking-[.14em] text-slate-400">查看范围</div>
          <div className="max-h-[300px] overflow-y-auto">
            {options.map(g => {
              const active = (g.id || '') === value
              return (
                <button key={g.id || '__all__'} type="button" onClick={() => { setOpen(false); onChange(g.id) }}
                  className={`flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${active ? 'bg-indigo-50 text-indigo-700' : 'text-slate-700 hover:bg-slate-50'}`}>
                  <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-[11px] font-semibold ${
                    active ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-500'
                  }`}>
                    {g.id ? g.name.slice(0, 1) : <Icon name="layers" className="h-3.5 w-3.5" />}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-xs font-medium">{g.name}</span>
                    {typeof g.member_count === 'number' && <span className="block text-[10px] text-slate-400">{g.member_count} 名成员</span>}
                  </span>
                  {active && <Icon name="check" className="h-3.5 w-3.5 shrink-0" />}
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

function Toast({ toast, onClose }: { toast: ToastItem | null; onClose: () => void }) {
  if (!toast) return null
  const tone = toast.kind === 'error'
    ? { icon: 'info' as const, ring: 'bg-rose-50 text-rose-600', bar: 'bg-rose-500' }
    : toast.kind === 'info'
      ? { icon: 'info' as const, ring: 'bg-slate-100 text-slate-600', bar: 'bg-slate-500' }
      : { icon: 'check' as const, ring: 'bg-emerald-50 text-emerald-600', bar: 'bg-emerald-500' }
  return (
    <div key={toast.id} className="fp-toast-in fixed right-4 top-4 z-[80] flex max-w-[min(360px,calc(100vw-2rem))] items-center gap-2.5 overflow-hidden rounded-2xl border border-slate-200 bg-white/95 py-2.5 pl-3 pr-2.5 shadow-[0_12px_36px_rgba(19,26,38,.14)] backdrop-blur-xl" role="status">
      <span className={`absolute left-0 top-0 h-full w-[3px] ${tone.bar}`} />
      <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${tone.ring}`}><Icon name={tone.icon} className="h-3.5 w-3.5" /></span>
      <span className="min-w-0 flex-1 truncate text-xs font-medium text-slate-800">{toast.text}</span>
      <button className="rounded-lg p-1 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700" onClick={onClose} aria-label="关闭提示"><Icon name="close" className="h-3 w-3" /></button>
    </div>
  )
}

function Switch({ label, checked, onChange, disabled = false }: {
  label: string; checked: boolean; onChange: (v: boolean) => boolean | void | Promise<boolean | void>; disabled?: boolean
}) {
  const [local, setLocal] = useState(checked)
  const [pending, setPending] = useState(false)
  useEffect(() => setLocal(checked), [checked])
  const handle = async () => {
    if (disabled || pending) return
    const next = !local
    setLocal(next)
    setPending(true)
    try {
      const result = await onChange(next)
      if (result === false) setLocal(checked)
    } catch {
      setLocal(checked)
    } finally {
      setPending(false)
    }
  }
  return (
    <button
      type="button"
      role="switch"
      aria-checked={local}
      aria-label={label}
      disabled={disabled}
      onClick={() => void handle()}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors duration-200 focus:outline-none focus-visible:ring-4 focus-visible:ring-indigo-500/15 ${
        local ? 'border-indigo-600 bg-indigo-600 shadow-sm' : 'border-slate-300 bg-slate-200'
      } ${pending ? 'opacity-70' : ''}`}
    >
      <span
        className={`inline-block h-[18px] w-[18px] transform rounded-full bg-white shadow-sm transition-transform duration-200 ${
          local ? 'translate-x-[22px]' : 'translate-x-[3px]'
        }`}
      />
    </button>
  )
}

function PackageCard({ item, onPick, onUnpick, onFollow, onHide, onLocation, onPickupCode, canHide, groupName }: {
  item: Parcel
  onPick: (item: Parcel) => void
  onUnpick: (item: Parcel) => void
  onFollow: (key: string) => void
  onHide: (key: string, hidden: boolean) => void
  onLocation: (item: Parcel) => void
  onPickupCode: (item: Parcel) => void
  canHide: boolean
  groupName?: string
}) {
  const picked = item.status === 'picked'
  const fresh = freshnessLabel(item)
  // 真实取件码优先；没扫到时按状态显示提示，运单号移到信息区，不再冒充取件码。
  const scannedCode = item.pickup_code
  const codeIsManual = item.pickup_code_source === 'manual'
  const codeText = scannedCode || (picked ? '已取件' : '未获取到取件码')
  return (
    <div className={`card rise p-4 transition hover:border-slate-300 sm:p-5 ${item.hidden ? 'border-slate-900/15 bg-slate-50/40' : ''} ${fresh?.text === '超时未取' ? 'border-rose-200' : ''}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <PlatformMark platform={item.platform} size={40} />
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className={scannedCode
                ? 'font-mono text-xl font-semibold tracking-[.02em] text-slate-900'
                : 'text-base font-medium text-slate-400'}
                title={scannedCode
                  ? (codeIsManual ? '人工补填的取件码，扫到真实取件码后会自动替换' : '平台回传的取件码')
                  : '平台还没扫到取件码，可以手动填写'}>
                {codeText}
              </span>
              {codeIsManual && <span className="badge ring-1 border-slate-300 bg-slate-50 text-[10px] text-slate-500">手动</span>}
              {!scannedCode && (
                <button className="btn shrink-0 px-1.5 py-0.5 text-[10px]" title="平台没扫到取件码？手动填写一个"
                  onClick={() => onPickupCode(item)}>{codeIsManual ? '修改' : '填写取件码'}</button>
              )}
              <StatusBadge item={item} />
              {/* 必须用 !! 转布尔：后端返回的是 SQLite 整数 0/1，
                  直接写 {item.hidden && ...} 时 hidden=0 会被 React 当成
                  可渲染节点输出一个「0」，卡片上就多出一个孤零零的 0。 */}
              {!!item.hidden && <span className="badge ring-1 border-slate-300 bg-slate-900 text-white"><Icon name="eyeoff" className="h-3 w-3" />私密</span>}
              {fresh && <span className={`badge ring-1 ${fresh.cls}`}>{fresh.text}</span>}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-500">
              <span>{platformName(item.platform)}</span>
              <span className="text-slate-300">·</span>
              <span>{item.owner || '—'}</span>
              <span className="text-slate-300">·</span>
              <span>{groupName || (item.group_id?.startsWith('self:') ? '我的取件' : item.group_id) || '未分组'}</span>
              {typeof item.age_hours === 'number' && (
                <><span className="text-slate-300">·</span><span>存放 {item.age_hours >= 24 ? `${Math.floor(item.age_hours / 24)} 天` : `${Math.round(item.age_hours)} 小时`}</span></>
              )}
            </div>
          </div>
        </div>
        <div className="flex w-full flex-wrap gap-2 sm:w-auto">
          {picked ? (
            <button className="btn py-1.5 text-xs" onClick={() => onUnpick(item)}><Icon name="undo" className="h-3.5 w-3.5" />撤销</button>
          ) : (
            <button className="btn btn-accent py-1.5 text-xs" onClick={() => onPick(item)}><Icon name="check" className="h-3.5 w-3.5" />标记已取</button>
          )}
          {item.pick_override === 'arrived' && (
            <button className="btn py-1.5 text-xs" onClick={() => onFollow(item.hub_key)}>恢复跟随</button>
          )}
          {canHide && (
            <button className={`btn py-1.5 text-xs ${item.hidden ? '' : 'btn-accent'}`}
              title={item.hidden ? '恢复在群内显示' : '设为私密，群成员将看不到这一件'}
              onClick={() => onHide(item.hub_key, !item.hidden)}>
              <Icon name={item.hidden ? 'eye' : 'eyeoff'} className="h-3.5 w-3.5" />
              {item.hidden ? '恢复共享' : '设为私密'}
            </button>
          )}
        </div>
      </div>
      <div className="mt-4 grid gap-x-3 gap-y-1.5 border-t border-slate-100 pt-3 text-[11px] leading-5 text-slate-500 sm:grid-cols-2 lg:grid-cols-3">
        <div className="flex min-w-0 items-center gap-1">
          <span className="mr-0.5 shrink-0 text-slate-400">存放点</span>
          <span className="truncate" title={item.location || item.station || ''}>
            {item.location || item.station || '未识别'}
          </span>
          {canHide && (
            <button className="btn shrink-0 px-1.5 py-0.5 text-[10px]" title="识别不准？手动修改存放点"
              onClick={() => onLocation(item)}>修改</button>
          )}
        </div>
        <div className="min-w-0 truncate" title={item.goods || ''}>
          <span className="mr-1.5 text-slate-400">商品</span>{item.goods || '—'}
        </div>
        <div className="whitespace-nowrap" title={item.arrived_at ? '平台回传的到站时间' : '首次抓到这件的时间'}>
          <span className="mr-1.5 text-slate-400">送达</span>{fmtTime(item.arrived_at || item.first_seen)}
        </div>
        <div className="whitespace-nowrap">
          <span className="mr-1.5 text-slate-400">签收</span>{fmtTime(item.picked_at)}
        </div>
        <div className="min-w-0 truncate" title={item.courier || ''}>
          <span className="mr-1.5 text-slate-400">快递公司</span>{item.courier || '—'}
        </div>
        <div className="min-w-0 truncate" title={item.tracking || ''}>
          <span className="mr-1.5 text-slate-400">运单号</span>{item.tracking || '—'}
        </div>
      </div>
    </div>
  )
}

export default function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [items, setItems] = useState<Parcel[]>([])
  const [packageSearch, setPackageSearch] = useState('')
  const [pendingPage, setPendingPage] = useState(1)
  const [pickedPage, setPickedPage] = useState(1)
  const [manualPlatform, setManualPlatform] = useState('taobao')
  const [manualCode, setManualCode] = useState('')
  const [manualGoods, setManualGoods] = useState('')
  const [manualLocation, setManualLocation] = useState('')
  const [manualGroup, setManualGroup] = useState('')
  const [locationKey, setLocationKey] = useState('')
  const [locationDraft, setLocationDraft] = useState('')
  const [pickupKey, setPickupKey] = useState('')
  const [pickupDraft, setPickupDraft] = useState('')
  const [accounts, setAccounts] = useState<BindAccount[]>([])
  const [qrToken, setQrToken] = useState('')
  const [tab, setTab] = useState<Tab>('pending')
  const [toast, setToast] = useState<ToastItem | null>(null)
  const [busy, setBusy] = useState(false)
  const [view, setView] = useState('')
  const [viewSaving, setViewSaving] = useState(false)
  const [dataError, setDataError] = useState('')
  const [accountError, setAccountError] = useState('')
  const [loginId, setLoginId] = useState('')
  const [loginPw, setLoginPw] = useState('')
  const [loginMsg, setLoginMsg] = useState('')
  const [showRegister, setShowRegister] = useState(false)
  const [regId, setRegId] = useState('')
  const [regName, setRegName] = useState('')
  const [regPw, setRegPw] = useState('')
  const [qr, setQr] = useState<QrState | null>(null)
  const [assistOpen, setAssistOpen] = useState(false)
  const [assistShot, setAssistShot] = useState('')
  const [assistMime, setAssistMime] = useState('image/jpeg')
  const [assistUrl, setAssistUrl] = useState('')
  const [assistStatus, setAssistStatus] = useState('')
  const [assistError, setAssistError] = useState('')
  const assistTsRef = useRef(0)
  const [assistRefresh, setAssistRefresh] = useState(0)
  const [assistText, setAssistText] = useState('')
  // 人工协助：拖动滑块用的起点/轨迹/耗时，以及画面原图尺寸（画拖动轨迹用）
  const dragRef = useRef<{ active: boolean; x: number; y: number; t0: number }>({ active: false, x: 0, y: 0, t0: 0 })
  const [assistTrail, setAssistTrail] = useState<{ x: number; y: number }[]>([])
  const [assistNat, setAssistNat] = useState({ w: 0, h: 0 })
  const [bindPickerFor, setBindPickerFor] = useState('')
  const [cookieTarget, setCookieTarget] = useState<{ account: string; platform: string } | null>(null)
  const [cookieText, setCookieText] = useState('')
  const [cookieMsg, setCookieMsg] = useState('')
  const [version, setVersion] = useState<Version | null>(null)
  const [showVersion, setShowVersion] = useState(false)
  const [meName, setMeName] = useState('')
  const [meOld, setMeOld] = useState('')
  const [meNew, setMeNew] = useState('')
  const [avatarBusy, setAvatarBusy] = useState(false)
  const [mcOld, setMcOld] = useState('')
  const [mcNew, setMcNew] = useState('')
  const [newMemberId, setNewMemberId] = useState('')
  const [newMemberName, setNewMemberName] = useState('')
  const [newMemberPw, setNewMemberPw] = useState('')
  const [userGroups, setUserGroups] = useState<UserGroup[]>([])
  const [invites, setInvites] = useState<Invite[]>([])
  const [joinRequests, setJoinRequests] = useState<JoinRequests>({ incoming: [], outgoing: [] })
  const [seenMarks, setSeenMarks] = useState<SeenMarks>(() => readSeenMarks())
  const [pullGroup, setPullGroup] = useState('')
  const [newGroupId, setNewGroupId] = useState('')
  const [newGroupName, setNewGroupName] = useState('')
  const [notes, setNotes] = useState<Note[]>([])
  const [noteQuery, setNoteQuery] = useState('')
  const [notePage, setNotePage] = useState(1)
  const [noteTotal, setNoteTotal] = useState(0)
  const [noteUnreadCount, setNoteUnreadCount] = useState(0)
  const [noteHiddenTotal, setNoteHiddenTotal] = useState(0)
  const [noteSelected, setNoteSelected] = useState<number[]>([])
  const [groupMembers, setGroupMembers] = useState<GroupMember[]>([])
  const [groupMembersFor, setGroupMembersFor] = useState('')
  const [membersGroup, setMembersGroup] = useState('')
  const [notifyPrefs, setNotifyPrefs] = useState<NotifyPrefs>(emptyPrefs)
  const [notifyTesting, setNotifyTesting] = useState('')
  const [notifyPickerOpen, setNotifyPickerOpen] = useState(false)
  const [notifyEditing, setNotifyEditing] = useState<NotifyChannel | ''>('')
  const [notifyDraft, setNotifyDraft] = useState('')
  const [inviteGroup, setInviteGroup] = useState('')
  const [joinCode, setJoinCode] = useState('')
  const [msgGroup, setMsgGroup] = useState('')
  const [msgTo, setMsgTo] = useState('')
  const [msgText, setMsgText] = useState('')
  const [transferTo, setTransferTo] = useState('')
  const [deleteConfirm, setDeleteConfirm] = useState('')
  const [challenge, setChallenge] = useState<any>(null)
  const [captchaText, setCaptchaText] = useState('')
  const [slideToken, setSlideToken] = useState('')
  const [formHash, setFormHash] = useState(location.hash)
  const challengeLoadedRef = useRef(false)
  const scanRef = useRef(0)
  const toastTimer = useRef<number | null>(null)
  const toastSeq = useRef(0)
  const scopeRef = useRef('')
  const switchingRef = useRef(false)
  const noteQueryRef = useRef('')
  const notePageRef = useRef(1)
  const loadBusyRef = useRef(false)
  const liveBusyRef = useRef(false)
  const autoReadRef = useRef(false)
  const seenUserIdRef = useRef<string | undefined>(undefined)
  const lastCountsRef = useRef<{ pending: number; picked: number; incoming: number; notes: number } | null>(null)

  const notify = useCallback((msg: string, kind?: ToastKind, duration = 2600) => {
    const resolved: ToastKind = kind || (/失败|错误|不可用|超时|无效|无权/.test(msg) ? 'error'
      : /^请|^至少/.test(msg) ? 'info' : 'success')
    setToast({ id: ++toastSeq.current, text: msg, kind: resolved })
    if (toastTimer.current) window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setToast(null), duration)
  }, [])

  const markSeen = useCallback((key: SeenKey) => {
    setSeenMarks(prev => ({ ...prev, [key]: Date.now() }))
  }, [])

  const loadChallenge = useCallback(async () => {
    challengeLoadedRef.current = true
    setSlideToken('')
    setCaptchaText('')
    try { setChallenge(await api('/api/v1/login/challenge')) } catch { setChallenge(null) }
  }, [])

  const loadInvites = useCallback(async () => {
    try { setInvites((await api<{ invites: Invite[] }>('/api/v1/invites')).invites || []) }
    catch { setInvites([]) }
  }, [])

  const loadJoinRequests = useCallback(async () => {
    try {
      const data = await api<JoinRequests>('/api/v1/join-requests')
      setJoinRequests({ incoming: data.incoming || [], outgoing: data.outgoing || [] })
    } catch { setJoinRequests({ incoming: [], outgoing: [] }) }
  }, [])

  const loadNotes = useCallback(async (gid = '', page = notePageRef.current) => {
    try {
      const query = new URLSearchParams({
        q: noteQueryRef.current, limit: String(NOTE_PAGE_SIZE), offset: String((page - 1) * NOTE_PAGE_SIZE),
      })
      if (gid) query.set('group_id', gid)
      const data = await api<{ notes: Note[]; total: number; unread_count: number; hidden_total: number }>(
        `/api/v1/notes?${query.toString()}`)
      const total = Number(data.total || 0)
      const pages = Math.max(1, Math.ceil(total / NOTE_PAGE_SIZE))
      const safePage = Math.min(Math.max(1, page), pages)
      if (safePage !== page) {
        notePageRef.current = safePage
        setNotePage(safePage)
        await loadNotes(gid, safePage)
        return
      }
      setNotes(data.notes || [])
      setNoteTotal(total)
      setNoteUnreadCount(Number(data.unread_count || 0))
      setNoteHiddenTotal(Number(data.hidden_total || 0))
      setNoteSelected(prev => prev.filter(id => (data.notes || []).some(n => n.id === id)))
    } catch {
      setNotes([]); setNoteTotal(0); setNoteUnreadCount(0); setNoteHiddenTotal(0); setNoteSelected([])
    }
  }, [])

  const markNotesRead = useCallback(async (ids: number[]) => {
    if (!ids.length) return
    const newly = ids.filter(id => notes.find(n => n.id === id && !n.read))
    setNotes(prev => prev.map(n => ids.includes(n.id) ? { ...n, read: true } : n))
    if (newly.length) setNoteUnreadCount(c => Math.max(0, c - newly.length))
    try { await post('/api/v1/notes/read', { ids }) }
    catch (e: any) {
      notify(`标记已读失败：${e.message}`, 'error')
      void loadNotes(scopeRef.current)
    }
  }, [loadNotes, notify, notes])

  const markAllNotesRead = useCallback(async () => {
    if (!noteUnreadCount) return
    setNotes(prev => prev.map(n => ({ ...n, read: true })))
    setNoteUnreadCount(0)
    try {
      await post('/api/v1/notes/read_all', { group_id: scopeRef.current, q: noteQueryRef.current })
      await loadNotes(scopeRef.current, notePageRef.current)
    } catch (e: any) {
      notify(`全部已读失败：${e.message}`, 'error')
      void loadNotes(scopeRef.current, notePageRef.current)
    }
  }, [loadNotes, notify, noteUnreadCount])

  const searchNotes = useCallback((value: string) => {
    noteQueryRef.current = value
    notePageRef.current = 1
    setNoteQuery(value)
    setNotePage(1)
    void loadNotes(scopeRef.current, 1)
  }, [loadNotes])

  const goNotePage = useCallback((page: number) => {
    notePageRef.current = page
    setNotePage(page)
    void loadNotes(scopeRef.current, page)
  }, [loadNotes])

  const clearNotes = useCallback(async (ids: number[]) => {
    if (!ids.length) return
    if (!window.confirm(`清除这 ${ids.length} 条留言的显示？记录仍会保留在后台数据库。`)) return
    const snapshot = notes
    setNotes(prev => prev.filter(n => !ids.includes(n.id)))
    setNoteSelected([])
    setNoteTotal(c => Math.max(0, c - ids.length))
    setNoteHiddenTotal(c => c + ids.length)
    notify(`已清除 ${ids.length} 条留言显示，后台记录仍保留`)
    try {
      await post('/api/v1/notes/hide', { ids, hidden: true })
      await loadNotes(scopeRef.current, notePageRef.current)
    } catch (e: any) {
      setNotes(snapshot)
      notify(`清除失败：${e.message}`, 'error')
      void loadNotes(scopeRef.current, notePageRef.current)
    }
  }, [loadNotes, notify, notes])

  const clearAllNotes = useCallback(async () => {
    if (!noteTotal) return
    if (!window.confirm(`清除当前范围内全部 ${noteTotal} 条留言的显示？记录仍会保留在后台数据库。`)) return
    const snapshot = notes
    setNotes([]); setNoteSelected([]); setNoteHiddenTotal(c => c + noteTotal); setNoteTotal(0)
    notePageRef.current = 1; setNotePage(1)
    notify(`已清除 ${noteTotal} 条留言显示，后台记录仍保留`)
    try {
      await post('/api/v1/notes/hide_all', { group_id: scopeRef.current })
      await loadNotes(scopeRef.current, 1)
    } catch (e: any) {
      setNotes(snapshot)
      notify(`清除失败：${e.message}`, 'error')
      void loadNotes(scopeRef.current, 1)
    }
  }, [loadNotes, notify, noteTotal, notes])

  const loadGroupMembers = useCallback(async (gid: string) => {
    if (!gid) return
    // 权限由后端 /groups/members 统一校验（非本组成员返回 403）。
    // 这里不能再拿 userGroups 做前置拦截：刚建组/刚入组时 me 尚未刷新，
    // userGroups 还是旧数据，会把本组成员的候选错误地清空。
    setGroupMembersFor(gid)
    try { setGroupMembers((await api<{ members: GroupMember[] }>(`/api/v1/groups/members?group_id=${encodeURIComponent(gid)}`)).members || []) }
    catch { setGroupMembers([]); setGroupMembersFor('') }
  }, [])

  const load = useCallback(async () => {
    if (loadBusyRef.current) return
    loadBusyRef.current = true
    try {
      const m = await api<Me>('/api/v1/me')
      setMe(m)
      if (!m.logged_in) {
        setItems([]); setAccounts([]); scopeRef.current = ''
        if (!challengeLoadedRef.current) void loadChallenge()
        return
      }
      const serverView = m.settings?.admin_view_groups || ''
      if (!switchingRef.current) {
        setView(serverView)
        scopeRef.current = serverView
      }
      const scope = scopeRef.current
      const q = scope ? `&group_id=${encodeURIComponent(scope)}` : ''
      setMeName(m.user?.username || '')
      setUserGroups(m.user_groups || [])
      setNotifyPrefs(m.notify_prefs || emptyPrefs)
      try {
        const a = await api<{ items: Parcel[] }>(`/api/v1/all?limit=1000${q}`)
        setItems(normalizeParcels(a.items || [])); setDataError('')
      } catch { setDataError('取件数据暂不可用，请稍后重试'); setItems([]) }
      try {
        const s = await api<{ accounts: BindAccount[]; qr_token: string }>('/api/v1/scan/accounts')
        setAccounts(s.accounts || []); setQrToken(s.qr_token || ''); setAccountError('')
      } catch {
        setAccounts([]); setQrToken('')
        setAccountError('绑定服务暂不可用，扫码 / Cookie 入口暂时不能操作')
      }
      await Promise.all([loadInvites(), loadJoinRequests(), loadNotes(scope)])
    } catch { /* api() 已处理 401 */ }
    finally { loadBusyRef.current = false }
  }, [loadChallenge, loadInvites, loadJoinRequests, loadNotes])

  // 轻量静默刷新：只拉角标和列表数据，不碰扫码绑定等重接口。
  const refreshLive = useCallback(async () => {
    if (liveBusyRef.current || loadBusyRef.current) return
    liveBusyRef.current = true
    try {
      const m = await api<Me>('/api/v1/me')
      setMe(m)
      if (!m.logged_in) return
      setUserGroups(m.user_groups || [])
      const serverView = m.settings?.admin_view_groups || ''
      if (!switchingRef.current) {
        setView(serverView)
        scopeRef.current = serverView
      }
      const scope = scopeRef.current
      const q = scope ? `&group_id=${encodeURIComponent(scope)}` : ''
      const [a] = await Promise.all([
        api<{ items: Parcel[] }>(`/api/v1/all?limit=1000${q}`),
        loadJoinRequests(),
        loadNotes(scope),
      ])
      setItems(normalizeParcels(a.items || [])); setDataError('')
    } catch { /* 后台静默刷新，失败不影响当前操作 */ }
    finally { liveBusyRef.current = false }
  }, [loadJoinRequests, loadNotes])

  useEffect(() => {
    void load()
    api<Version>('/api/v1/version').then(setVersion).catch(() => {})
    // 全量数据 30 秒一次；角标 / 留言 / 待确认 6 秒静默刷新一次。
    const fullTimer = window.setInterval(() => { if (!document.hidden) void load() }, 30000)
    const liveTimer = window.setInterval(() => { if (!document.hidden) void refreshLive() }, 6000)
    const onVisible = () => { if (!document.hidden) void refreshLive() }
    const onNeedLogin = () => setMe(prev => (prev ? { ...prev, logged_in: false } : prev))
    const onPermission = (e: Event) => {
      const d = (e as CustomEvent<{ message?: string; hint?: string }>).detail || {}
      notify(d.hint || d.message || '没有权限执行该操作', 'error', 6000)
    }
    const onHash = () => setFormHash(location.hash)
    window.addEventListener('fp:need-login', onNeedLogin)
    window.addEventListener('fp:permission-denied', onPermission)
    window.addEventListener('hashchange', onHash)
    window.addEventListener('focus', onVisible)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.clearInterval(fullTimer)
      window.clearInterval(liveTimer)
      window.removeEventListener('fp:need-login', onNeedLogin)
      window.removeEventListener('fp:permission-denied', onPermission)
      window.removeEventListener('hashchange', onHash)
      window.removeEventListener('focus', onVisible)
      document.removeEventListener('visibilitychange', onVisible)
      scanRef.current++
      if (toastTimer.current) window.clearTimeout(toastTimer.current)
    }
  }, [load, refreshLive, notify])

  // 人工协助：每 1.2s 拉一次容器浏览器画面，遇到验证码/安全验证时由用户自己点选输入。
  useEffect(() => {
    if (!assistOpen || !qr) return
    let alive = true
    let fails = 0
    const target = { account: qr.account, platform: qr.platform }
    const pull = async () => {
      try {
        const j = await api<{
          view?: { shot?: string; mime?: string; url?: string; state?: string; error?: string; ts?: number; message?: string }
          task?: { state?: string }
        }>(`/api/v1/scan/assist?account=${encodeURIComponent(target.account)}`
          + `&platform=${encodeURIComponent(target.platform)}`
          + `&since=${assistTsRef.current || 0}`)
        if (!alive) return
        fails = 0
        const v = j.view || {}
        if (v.shot) {
          setAssistShot(v.shot)
          setAssistMime(v.mime || 'image/jpeg')
          assistTsRef.current = Number(v.ts) || assistTsRef.current
        }
        if (v.url) setAssistUrl(v.url)
        setAssistStatus(v.state || '')
        setAssistError(v.error || (v.message || ''))
        if (['done', 'error', 'timeout'].includes(j.task?.state || '')) {
          setAssistError('登录任务已结束，请关闭窗口后重新点「绑定」。')
        }
      } catch (e: any) {
        if (!alive) return
        fails++
        if (fails >= 3) {
          setAssistError(`画面获取失败：${e.message || '采集器暂时不可用'}。可点「刷新画面」重试。`)
        }
      }
    }
    void pull()
    const timer = window.setInterval(() => void pull(), 1200)
    return () => { alive = false; window.clearInterval(timer) }
  }, [assistOpen, qr?.account, qr?.platform, assistRefresh])

  async function assistAction(kind: string, extra: Record<string, string | number> = {}) {
    if (!qr) return
    try {
      await post('/api/v1/scan/assist/action', {
        account: qr.account, platform: qr.platform,
        action: { kind, ...extra },
      })
    } catch (e: any) { notify(`操作失败：${e.message}`) }
  }

  // 把画面上的鼠标坐标换算成采集器浏览器视口坐标（截图 original 尺寸 = 视口尺寸）
  function assistXY(e: ReactPointerEvent<HTMLImageElement>) {
    const el = e.currentTarget
    const rect = el.getBoundingClientRect()
    return {
      x: Math.round((e.clientX - rect.left) * (el.naturalWidth || rect.width) / rect.width),
      y: Math.round((e.clientY - rect.top) * (el.naturalHeight || rect.height) / rect.height),
    }
  }

  function assistPointerDown(e: ReactPointerEvent<HTMLImageElement>) {
    if (e.button !== 0) return
    const p = assistXY(e)
    dragRef.current = { active: true, x: p.x, y: p.y, t0: Date.now() }
    setAssistTrail([p])
    try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* ignore */ }
  }

  function assistPointerMove(e: ReactPointerEvent<HTMLImageElement>) {
    if (!dragRef.current.active) return
    const p = assistXY(e)
    setAssistTrail(prev => prev.length && (prev[prev.length - 1].x === p.x && prev[prev.length - 1].y === p.y)
      ? prev : [...prev, p])
  }

  function assistPointerUp(e: ReactPointerEvent<HTMLImageElement>) {
    if (!dragRef.current.active) return
    const p = assistXY(e)
    const start = dragRef.current
    dragRef.current.active = false
    setAssistTrail([])
    try { e.currentTarget.releasePointerCapture(e.pointerId) } catch { /* ignore */ }
    const dist = Math.abs(p.x - start.x) + Math.abs(p.y - start.y)
    if (dist < 6) {
      void assistAction('click', { x: start.x, y: start.y })
    } else {
      // 拖动：把起点、终点和耗时都发给采集器，用它逐步移动模拟真人轨迹
      void assistAction('drag', { x: start.x, y: start.y, x2: p.x, y2: p.y, ms: Date.now() - start.t0 })
    }
  }

  async function withBusy(fn: () => Promise<void>) {
    setBusy(true)
    try { await fn() } finally { setBusy(false) }
  }

  function openForm(kind: FormKind, params?: Record<string, string>) {
    const query = params ? '?' + new URLSearchParams(params).toString() : ''
    location.hash = `#/form/${kind}${query}`
    setFormHash(location.hash)
    if (kind === 'invite' || kind === 'personal-invite') void loadInvites()
    if (kind === 'invite' && params?.group) setInviteGroup(params.group)
    if (kind === 'requests') { void loadJoinRequests(); markSeen('groups') }
    if (kind === 'create-group') { setNewGroupId(''); setNewGroupName('') }
    if (kind === 'members') {
      const gid = params?.group || ''
      setMembersGroup(gid)
      if (gid) void loadGroupMembers(gid)
    }
    if (kind === 'transfer') {
      // 转让候选必须来自当前组，而不是组长主组 / leader/members（后者依赖「组员管理」开关）。
      const gid = params?.group || ''
      if (gid) void loadGroupMembers(gid)
    }
    if (kind === 'join' && userGroups.length === 1) setPullGroup(userGroups[0].id)
    if (kind === 'message') {
      const groups = isAdmin ? (me?.groups || []) : userGroups
      const wanted = params?.group
        || (isAdmin && scopeRef.current ? scopeRef.current : '')
        || (groups.some(g => g.id === msgGroup) ? msgGroup : groups[0]?.id)
      if (wanted) setMsgGroup(wanted)
      void loadNotes(scopeRef.current)
      // 成员列表由下面的 useEffect 按当前表单组统一加载，避免请求 default 等无效组。
    }
    if (kind === 'manual') {
      const gid = params?.group || (me?.user?.role === 'admin' && scopeRef.current
        ? scopeRef.current
        : (userGroups.some(g => g.id === msgGroup) ? msgGroup
          : (userGroups[0]?.id || me?.user?.group_id || '')))
      setManualGroup(gid); setManualPlatform('taobao'); setManualCode(''); setManualGoods(''); setManualLocation('')
    }
    if (kind === 'location') {
      setLocationKey(params?.key || '')
      setLocationDraft(params?.place || '')
    }
    if (kind === 'pickup') {
      setPickupKey(params?.key || '')
      setPickupDraft(params?.code || '')
    }
  }

  function closeForm() {
    history.pushState('', document.title, location.pathname + location.search)
    setFormHash('')
  }

  const formMatch = /^#\/form\/([a-z-]+)(?:\?(.*))?$/.exec(formHash)
  const formKind = formMatch?.[1] as FormKind | undefined
  const formParams = new URLSearchParams(formMatch?.[2] || '')

  // 打开写留言（含直接刷新带 hash 的页面）时，始终按真实可访问的组加载接收人。
  useEffect(() => {
    if (formKind !== 'message') return
    const admin = me?.user?.role === 'admin'
    const groups = admin ? (me?.groups || []) : userGroups
    const explicit = formParams.get('group') || ''
    const wanted = explicit
      || (groups.some(g => g.id === msgGroup) ? msgGroup : '')
      || (admin && scopeRef.current ? scopeRef.current : '')
      || groups[0]?.id || ''
    if (!wanted) return
    if (wanted !== msgGroup) { setMsgGroup(wanted); return }
    if (wanted !== groupMembersFor) void loadGroupMembers(wanted)
  }, [formKind, formHash, userGroups, me?.groups, me?.user?.role, msgGroup, groupMembersFor, loadGroupMembers])

  // 直接带 #/form/members?group=... 打开时也能加载名单。
  useEffect(() => {
    if (formKind !== 'members') return
    const gid = formParams.get('group') || ''
    if (!gid) return
    setMembersGroup(gid)
    if (gid !== groupMembersFor) void loadGroupMembers(gid)
  }, [formKind, formHash, groupMembersFor, loadGroupMembers])

  // 直接带 #/form/transfer?group=... 打开时加载当前组成员作为转让候选。
  useEffect(() => {
    if (formKind !== 'transfer') return
    const gid = formParams.get('group') || ''
    if (gid && gid !== groupMembersFor) void loadGroupMembers(gid)
  }, [formKind, formHash, groupMembersFor, loadGroupMembers])

  useEffect(() => { setPendingPage(1); setPickedPage(1) }, [packageSearch])

  function chooseMessageGroup(gid: string) {
    setMsgGroup(gid)
    // 从某个组的“写留言”入口进来时，手动切换组后清掉 hash 里的旧组参数。
    if (new URLSearchParams(location.hash.split('?')[1] || '').get('group')) {
      location.hash = '#/form/message'
      setFormHash(location.hash)
    }
  }

  async function doLogin() {
    setLoginMsg('登录中…')
    try {
      await post('/api/v1/login', {
        id: loginId.trim().toLowerCase(), password: loginPw,
        captcha_id: challenge?.captcha?.id, captcha_text: captchaText,
        slide_token: slideToken,
      })
      setLoginPw(''); setLoginMsg(''); await load()
    } catch (e: any) { setLoginMsg(e.message || '登录失败'); void loadChallenge() }
  }

  async function doLogout() {
    await post('/api/v1/logout').catch(() => {})
    setMe(prev => (prev ? { ...prev, logged_in: false } : prev))
    setItems([]); setAccounts([]); setQr(null); closeForm()
    void loadChallenge()
  }

  async function doRegister() {
    setLoginMsg('注册中…')
    try {
      await post('/api/v1/register', {
        id: regId.trim().toLowerCase(), username: regName.trim(), password: regPw,
      })
      setLoginMsg('注册成功，请登录'); setRegPw(''); setShowRegister(false)
    } catch (e: any) { setLoginMsg(e.message || '注册失败') }
  }

  async function changeView(next: string) {
    if (next === view || viewSaving) return
    const prev = view
    const label = next ? (me?.groups?.find(g => g.id === next)?.name || next) : '全部组'
    // 立即切换标签与数据范围，不等待网络；保存与刷新并行进行。
    scopeRef.current = next
    switchingRef.current = true
    notePageRef.current = 1
    setNotePage(1)
    setView(next)
    setViewSaving(true)
    try {
      await Promise.all([
        post('/api/v1/admin/settings', { admin_view_groups: next }),
        load(),
      ])
      notify(`已切换到「${label}」`)
    } catch (e: any) {
      scopeRef.current = prev
      setView(prev)
      await load()
      notify(`切换失败，已回到「${prev ? (me?.groups?.find(g => g.id === prev)?.name || prev) : '全部组'}」`, 'error')
    } finally {
      switchingRef.current = false
      setViewSaving(false)
    }
  }

  async function packageAction(path: string, key: string, confirmText?: string) {
    if (confirmText && !window.confirm(confirmText)) return
    const label = path.endsWith('pick_key') ? '已标记为已取，记录已归档'
      : path.endsWith('unpick') ? '已放回待取件'
        : '已恢复跟随平台状态'
    try { await post(path, { key }); notify(label); await load() }
    catch (e: any) { notify(`操作失败：${e.message}`, 'error') }
  }

  function pickPackage(item: Parcel) {
    const code = item.pickup_code || '（无取件码）'
    if (!window.confirm(`确认已取件？\n取件码：${code}\n确认后该包裹会移到「已取件」，仍可撤销。`)) return
    void packageAction('/api/v1/pick_key', item.hub_key)
  }

  function unpickPackage(item: Parcel) {
    const code = item.pickup_code || '（无取件码）'
    if (!window.confirm(`撤销「已取件」？\n取件码：${code}\n该包裹会回到「待取件」，超时角标可能重新出现。`)) return
    void packageAction('/api/v1/unpick', item.hub_key)
  }

  async function toggleHidden(key: string, hidden: boolean) {
    if (hidden && !window.confirm('设为私密后，群成员将看不到这一件取件码。确认继续？')) return
    const prev = items
    setItems(list => list.map(i => i.hub_key === key ? { ...i, hidden } : i))
    notify(hidden ? '已设为私密，群成员看不到这一件' : '已恢复群内共享')
    try {
      const j: any = await post('/api/v1/packages/hidden', { key, hidden })
      // 用服务端返回值对齐，避免 30 秒轮询前出现短暂不一致。
      setItems(list => list.map(i => i.hub_key === key ? { ...i, hidden: !!j?.hidden } : i))
    } catch (e: any) {
      setItems(prev)
      notify(`操作失败：${e.message}`, 'error')
    }
  }

  async function pollScan(id: number, account: string, platform: string) {
    for (let i = 0; i < 300; i++) {
      await delay(3000)
      if (id !== scanRef.current) return
      let j: any
      try {
        j = await api(`/api/v1/scan/status?account=${encodeURIComponent(account)}&platform=${encodeURIComponent(platform)}`)
      } catch { continue }
      const t = j.task
      if (!t || t.state === 'idle') continue
      if (t.state === 'waiting' || t.state === 'running') {
        const secure = !!(t.page_url && /certified|captcha|verify|security|aq\.jd\.com/i.test(t.page_url))
        setQr({
          account, platform, state: t.state, message: t.message || '等待扫码…',
          url: t.qr && t.qr_ts ? `${API_BASE}/qr/${t.qr}?t=${qrToken}&v=${t.qr_ts}` : '',
          secure: secure || !!t.assist, ts: t.qr_ts || 0, assist: !!t.assist,
        })
      } else if (t.state === 'done') {
        setQr({ account, platform, state: 'done', message: '绑定成功', url: '', secure: false, ts: 0 })
        notify('绑定成功'); scanRef.current++
        await load(); window.setTimeout(() => void load(), 9000)
        return
      } else {
        setQr({ account, platform, state: 'error', message: t.message || '失败', url: '', secure: false, ts: 0 })
        scanRef.current++
        return
      }
    }
    setQr({ account, platform, state: 'error', message: '等待超时，请重新绑定', url: '', secure: false, ts: 0 })
  }

  async function startBind(account: string, platform: string) {
    const id = ++scanRef.current
    setQr({ account, platform, state: 'running', message: '正在打开浏览器…', url: '', secure: false, ts: 0 })
    try {
      await post('/api/v1/scan/start', { account, platform, force: true })
      void pollScan(id, account, platform)
    } catch (e: any) {
      setQr({ account, platform, state: 'error', message: e.message, url: '', secure: false, ts: 0 })
    }
  }

  function openCookie(account: string, platform: string) {
    setCookieText(''); setCookieMsg('')
    scanRef.current++
    openForm('cookie', { account, platform })
  }

  async function saveCookie() {
    if (!formParams.get('account') || !cookieText.trim()) { setCookieMsg('请先粘贴 Cookie'); return }
    setCookieMsg('保存并验证中…')
    try {
      const j: any = await post('/api/v1/cookie/import', {
        account: formParams.get('account'), platform: formParams.get('platform'),
        cookie: cookieText.trim(), check: true,
      })
      if (j.ok === false) throw new Error(j.error || '导入失败')
      setCookieMsg(j.message || (j.verified === false ? 'Cookie 未生效' : '已导入'))
      if (j.verified !== false) window.setTimeout(() => void load(), 1200)
    } catch (e: any) { setCookieMsg(`失败：${e.message}`) }
  }

  function openUnbind(account: string, platform: string) {
    scanRef.current++
    openForm('unbind', { account, platform })
  }

  async function saveUnbind(clear: () => void) {
    const account = formParams.get('account'), platform = formParams.get('platform')
    if (!account || !platform) return
    setBusy(true)
    try {
      const j: any = await post('/api/v1/unbind', { account, platform })
      if (j.ok === false) throw new Error(j.error || '解绑失败')
      clear(); notify(`${platformName(platform)} 已解绑，历史取件记录保留`)
      await load()
    } catch (e: any) { notify(`解绑失败：${e.message}`) }
    finally { setBusy(false) }
  }

  async function rebind(account: string, platform: string) {
    if (!window.confirm(`换绑 ${platformName(platform)} · ${account}？\n当前登录态会先解除，再重新扫码；历史取件记录保留。`)) return
    setBusy(true)
    try {
      const j: any = await post('/api/v1/unbind', { account, platform })
      if (j.ok === false) throw new Error(j.error || '换绑失败')
      await load(); setBusy(false); await startBind(account, platform)
    } catch (e: any) { setBusy(false); notify(`换绑失败：${e.message}`) }
  }

  async function changePassword(oldPw: string, newPw: string, clear: () => void) {
    try {
      await post('/api/v1/me/password', { old: oldPw, new: newPw })
      clear(); notify('密码已修改'); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function changeUsername() {
    try {
      await post('/api/v1/me/username', { username: meName.trim() })
      notify('用户名已修改'); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function uploadAvatar(file?: File) {
    if (!file) return
    if (file.size > 2 * 1024 * 1024) { notify('头像不能超过 2 MB', 'error'); return }
    if (!/^image\/(png|jpe?g|webp|gif)$/i.test(file.type)) {
      notify('仅支持 PNG / JPG / WebP / GIF 图片', 'error'); return
    }
    setAvatarBusy(true)
    try {
      const data_url = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result || ''))
        reader.onerror = () => reject(new Error('读取图片失败'))
        reader.readAsDataURL(file)
      })
      await post('/api/v1/me/avatar', { data_url })
      notify('头像已更新'); await load()
    } catch (e: any) { notify(`上传失败：${e.message}`, 'error') }
    finally { setAvatarBusy(false) }
  }

  async function resetAvatar() {
    if (!window.confirm('恢复默认头像？已上传的图片会被删除。')) return
    setAvatarBusy(true)
    try {
      await post('/api/v1/me/avatar/reset')
      notify('已恢复默认头像'); await load()
    } catch (e: any) { notify(`失败：${e.message}`, 'error') }
    finally { setAvatarBusy(false) }
  }

  async function addMember() {
    try {
      await post('/api/v1/leader/user/add', {
        id: newMemberId.trim().toLowerCase(), username: newMemberName.trim(), password: newMemberPw,
      })
      setNewMemberId(''); setNewMemberName(''); setNewMemberPw('')
      notify('组员已添加'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function createInvite(kind: 'group' | 'personal', gid: string) {
    if (kind === 'group' && !gid) { notify('请先选择家庭组', 'error'); return }
    const exists = invites.some(inv => inv.kind === kind && (kind === 'personal' || inv.group_id === gid))
    if (exists && !window.confirm('已有一个有效邀请码，重新生成会让旧码立即失效。确认继续？')) return
    try {
      const j: any = await post('/api/v1/invite/create', { kind, group_id: gid })
      notify(`邀请码已生成：${j.invite?.code || ''}`)
      await loadInvites()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function requestJoin() {
    const code = joinCode.trim().toUpperCase()
    if (!code) { notify('请填写邀请码', 'error'); return }
    try {
      const j: any = await post('/api/v1/invite/request', { code, group_id: pullGroup })
      notify(j.message || '申请已提交，等待对方确认')
      setJoinCode(''); await loadJoinRequests(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function resolveRequest(req: JoinRequest, accept: boolean) {
    const action = accept ? '同意' : '拒绝'
    if (!window.confirm(`${action}这条入群申请？\n${req.text}\n确认后将${accept ? '立即加入对应群组' : '关闭该申请'}。`)) return
    try {
      const j: any = await post('/api/v1/join-request/resolve', { id: req.id, accept })
      notify(j.message || (accept ? '已同意' : '已拒绝'))
      await loadJoinRequests(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function createGroup() {
    const gid = newGroupId.trim().toLowerCase()
    const name = newGroupName.trim()
    if (!gid || !name) { notify('请填写群组 ID 和名称', 'error'); return }
    try {
      const j: any = await post('/api/v1/groups/create', { id: gid, name })
      notify(j.message || '群组已创建，你已成为组长')
      setNewGroupId(''); setNewGroupName(''); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function toggleShare(gid: string, enabled: boolean): Promise<boolean> {
    const name = userGroups.find(g => g.id === gid)?.name || gid
    const hint = enabled
      ? `确认开启「${name}」的取件码共享？本组成员的取件码会显示在共享看板。`
      : `确认关闭「${name}」的取件码共享？关闭后你的取件码不再出现在该组看板。`
    if (!window.confirm(hint)) return false
    setUserGroups(prev => prev.map(g => g.id === gid ? { ...g, share_enabled: enabled } : g))
    try {
      await post('/api/v1/groups/share', { group_id: gid, enabled })
      notify(enabled ? '已开启共享取件码' : '已关闭共享取件码')
      await load()
      return true
    } catch (e: any) {
      await load()
      notify(`切换失败：${e.message}`, 'error')
      return false
    }
  }

  async function leaveGroup(gid: string) {
    try {
      const j: any = await post('/api/v1/groups/leave', { group_id: gid })
      notify(j.message || '已退出'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function removeGroupMember(gid: string, uid: string, name: string) {
    const groupName = userGroups.find(g => g.id === gid)?.name || gid
    const hint = `确认将「${name}（${uid}）」从「${groupName}」剔除？\n\n`
      + '剔除后该成员不再看到本组取件码，其取件记录会从本组看板移出，但不会被删除，仍保留在对方个人空间；'
      + '系统会通过对方已配置的通知渠道告知。此操作需要再次确认。'
    if (!window.confirm(hint)) return
    try {
      const j: any = await post('/api/v1/groups/member/remove', { group_id: gid, id: uid })
      notify(j.message || '已剔除该成员')
      await loadGroupMembers(gid)
      await load()
    } catch (e: any) { notify(`剔除失败：${e.message}`, 'error') }
  }

  async function transferGroup(gid: string) {
    const to = transferTo.trim().toLowerCase()
    if (!gid || !to) { notify('请先选择要接任的组员', 'error'); return }
    try {
      const j: any = await post('/api/v1/groups/transfer', { group_id: gid, to_id: to })
      notify(j.message || '已转让'); setTransferTo(''); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function sendNote() {
    try {
      await post('/api/v1/notes', { group_id: msgGroup, to_id: msgTo, text: msgText })
      setMsgText('')
      const label = (isAdmin ? me?.groups : userGroups)?.find(g => g.id === msgGroup)?.name || '当前组'
      notify(`留言已发送到「${label}」`)
      closeForm()
      if (isAdmin && view && msgGroup && view !== msgGroup) await changeView(msgGroup)
      else await loadNotes(scopeRef.current)
    } catch (e: any) { notify(`失败：${e.message}`, 'error') }
  }

  async function sendManual() {
    if (!manualCode.trim()) { notify('请填写取件码'); return }
    try {
      await withBusy(async () => {
        await post('/api/v1/packages/manual', {
          platform: manualPlatform, pickup_code: manualCode.trim(),
          goods: manualGoods.trim(), location: manualLocation.trim(), group_id: manualGroup,
        })
      })
      setManualCode(''); setManualGoods(''); setManualLocation('')
      notify('取件码已录入，看板已同步'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function saveLocation() {
    if (!locationDraft.trim()) { notify('请填写存放点'); return }
    try {
      await withBusy(async () => {
        await post('/api/v1/packages/location', { key: locationKey, location: locationDraft.trim() })
      })
      notify('存放点已更新'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function savePickupCode() {
    const code = pickupDraft.trim()
    if (!code) { notify('请填写取件码'); return }
    try {
      await withBusy(async () => {
        await post('/api/v1/packages/pickup-code', { key: pickupKey, pickup_code: code })
      })
      notify('取件码已保存，扫到真实取件码后会自动替换'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function clearPickupCode() {
    try {
      await withBusy(async () => {
        await post('/api/v1/packages/pickup-code', { key: pickupKey, pickup_code: '' })
      })
      notify('已清除手动填写的取件码'); closeForm(); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  // 正在编辑的新渠道也要进入列表，否则点「+」后输入框无从渲染（看起来像没反应）。
  const configuredChannels = notifyChannels.filter(ch =>
    !!notifyPrefs[ch.id]?.target?.trim() || notifyEditing === ch.id)
  const availableChannels = notifyChannels.filter(ch =>
    !notifyPrefs[ch.id]?.target?.trim() && notifyEditing !== ch.id)

  function openNotifyEditor(k: NotifyChannel) {
    setNotifyDraft(notifyPrefs[k].target)
    setNotifyEditing(k)
  }

  async function saveNotify() {
    try {
      await post('/api/v1/me/notify', { channels: notifyPrefs })
      notify('提醒设置已生效'); await load()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  async function saveNotifyChannel(k: NotifyChannel) {
    const target = notifyDraft.trim()
    if (!target) { notify('请先填写目标地址'); return }
    const next = { ...notifyPrefs, [k]: { enabled: true, target } }
    setNotifyPrefs(next)
    try {
      await post('/api/v1/me/notify', { channels: next })
      setNotifyEditing(''); setNotifyDraft('')
      notify(`${notifyChannels.find(c => c.id === k)?.label || k} 已添加`)
      await load()
    } catch (e: any) { setNotifyPrefs(notifyPrefs); notify(`失败：${e.message}`, 'error') }
  }

  async function removeNotifyChannel(k: NotifyChannel) {
    const label = notifyChannels.find(c => c.id === k)?.label || k
    if (!window.confirm(`移除「${label}」通知方式？之后需要重新填写目标才能再启用。`)) return
    const next = { ...notifyPrefs, [k]: { enabled: false, target: '' } }
    setNotifyPrefs(next)
    try {
      await post('/api/v1/me/notify', { channels: next })
      notify('已移除，可重新添加该渠道')
    } catch (e: any) { setNotifyPrefs(notifyPrefs); notify(`失败：${e.message}`, 'error') }
  }

  async function toggleNotifyChannel(k: NotifyChannel, enabled: boolean) {
    const next = { ...notifyPrefs, [k]: { ...notifyPrefs[k], enabled } }
    setNotifyPrefs(next)
    try { await post('/api/v1/me/notify', { channels: next }) }
    catch (e: any) { setNotifyPrefs(notifyPrefs); notify(`失败：${e.message}`, 'error') }
  }

  async function testNotifyChannel(k: NotifyChannel, target: string) {
    if (!target.trim()) { notify('请先填写目标地址'); return }
    setNotifyTesting(k)
    try {
      const j: any = await post('/api/v1/me/notify/test', { channel: k, target: target.trim() })
      notify(j.message || '测试消息已发送')
    } catch (e: any) { notify(`失败：${e.message}`, 'error') }
    finally { setNotifyTesting('') }
  }

  async function deleteAccount() {
    try {
      const j: any = await post('/api/v1/me/delete', { confirm: deleteConfirm })
      notify(j.message || '账号已删除'); setMe(prev => (prev ? { ...prev, logged_in: false } : prev))
      setDeleteConfirm(''); closeForm()
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  const user = me?.user as User | undefined
  // 切换账号时读取该账号的已读时间戳；轮询不再覆盖它，避免刚看过的消息反复变「新」。
  useEffect(() => {
    const uid = user?.id
    if (!uid || seenUserIdRef.current === uid) return
    seenUserIdRef.current = uid
    setSeenMarks(readSeenMarks(uid))
  }, [user?.id])
  useEffect(() => {
    if (user?.id) writeSeenMarks(user.id, seenMarks)
  }, [seenMarks, user?.id])

  const isAdmin = user?.role === 'admin'
  const isLeader = !!me?.can_manage_members
  const writeGroups = isAdmin ? (me?.groups || []) : userGroups
  const unreadNotes = noteUnreadCount
  const viewIds = useMemo(() => view.split(',').map(s => s.trim()).filter(Boolean), [view])
  const visibleItems = useMemo(() => {
    if (!isAdmin || !viewIds.length) return items
    return items.filter(i => !!i.group_id && viewIds.includes(i.group_id))
  }, [items, isAdmin, viewIds])
  const pending = visibleItems.filter(isPending).sort((a, b) => String(a.arrived_at || '').localeCompare(String(b.arrived_at || '')))
  const picked = visibleItems.filter(i => i.status === 'picked').sort((a, b) => String(b.picked_at || '').localeCompare(String(a.picked_at || '')))
  const pendingFiltered = pending.filter(p => packageMatches(p, packageSearch))
  const pickedFiltered = picked.filter(p => packageMatches(p, packageSearch))
  const pendingPageSafe = Math.min(pendingPage, Math.max(1, Math.ceil(pendingFiltered.length / PAGE_SIZE)))
  const pickedPageSafe = Math.min(pickedPage, Math.max(1, Math.ceil(pickedFiltered.length / PAGE_SIZE)))
  const pagedPending = pendingFiltered.slice((pendingPageSafe - 1) * PAGE_SIZE, pendingPageSafe * PAGE_SIZE)
  const pagedPicked = pickedFiltered.slice((pickedPageSafe - 1) * PAGE_SIZE, pickedPageSafe * PAGE_SIZE)
  const transit = visibleItems.filter(i => ['transit', 'delivering', 'pendingShipment'].includes(i.status)).length
  const groupName = (id?: string | null) => {
    if (!id) return '未分组'
    if (id.startsWith('self:')) return '我的取件'
    return me?.groups?.find(g => g.id === id)?.name || id
  }
  const viewLabel = isAdmin
    ? (view ? view.split(',').map(id => groupName(id)).join(' / ') : '全部组')
    : (userGroups.find(g => g.id === user?.group_id)?.name || groupName(user?.group_id))
  const canEditPw = isAdmin || me?.settings?.allow_self_edit_password === '1'
  const canEditName = isAdmin || me?.settings?.allow_self_edit_username === '1'
  const visibleAccounts = useMemo(() => {
    if (!isAdmin || !viewIds.length) return accounts
    return accounts.filter(a => (a.group_ids || []).some(g => viewIds.includes(g)))
  }, [accounts, isAdmin, viewIds])
  const visibleNotes = useMemo(() => {
    if (!isAdmin || !viewIds.length) return notes
    return notes.filter(n => viewIds.includes(n.group_id))
  }, [notes, isAdmin, viewIds])
  const groupedAccounts = useMemo(() => {
    const map = new Map<string, BindAccount[]>()
    visibleAccounts.forEach(a => {
      const key = a.account || '未命名'
      if (!map.has(key)) map.set(key, [])
      map.get(key)!.push(a)
    })
    return Array.from(map.entries())
  }, [visibleAccounts])
  const hour = new Date().getHours()
  const greeting = hour < 6 ? '夜深了' : hour < 12 ? '早上好' : hour < 14 ? '中午好' : hour < 18 ? '下午好' : '晚上好'
  const today = new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })
  const overdueCount = pending.filter(p => p.freshness === 'overdue').length
  const pendingNewCount = pending.filter(p => itemTime(p.arrived_at || p.first_seen) > (seenMarks.pending || 0)).length
  const pickedNewCount = picked.filter(p => itemTime(p.picked_at) > (seenMarks.picked || 0)).length
  const incomingNewCount = joinRequests.incoming.filter(r => itemTime(r.created_at) > (seenMarks.groups || 0)).length

  // 当前正停留的栏目视为「已看过」；超时未取的红色角标不受影响，直到标记已取件。
  useEffect(() => {
    if (!me?.logged_in) return
    if (tab === 'pending' && pendingNewCount) markSeen('pending')
    if (tab === 'picked' && pickedNewCount) markSeen('picked')
    if (tab === 'groups' && incomingNewCount) markSeen('groups')
  }, [tab, pendingNewCount, pickedNewCount, incomingNewCount, me?.logged_in, markSeen])

  // 停留在留言页时，新留言到达即自动标记已读并清掉角标。
  useEffect(() => {
    if (!me?.logged_in || tab !== 'notes' || !noteUnreadCount || autoReadRef.current) return
    autoReadRef.current = true
    void markAllNotesRead().finally(() => { autoReadRef.current = false })
  }, [tab, noteUnreadCount, me?.logged_in, markAllNotesRead])

  // 静默刷新发现新内容时给一次轻提示；用户正停留的栏目不再重复提示。
  useEffect(() => {
    if (!me?.logged_in) { lastCountsRef.current = null; return }
    const now = {
      pending: pendingNewCount, picked: pickedNewCount,
      incoming: incomingNewCount, notes: unreadNotes,
    }
    const prev = lastCountsRef.current
    lastCountsRef.current = now
    if (!prev) return
    const parts: string[] = []
    if (now.pending > prev.pending && tab !== 'pending') parts.push(`${now.pending - prev.pending} 件新到包裹`)
    if (now.picked > prev.picked && tab !== 'picked') parts.push(`${now.picked - prev.picked} 件新归档`)
    if (now.incoming > prev.incoming && tab !== 'groups') parts.push(`${now.incoming - prev.incoming} 条待确认`)
    if (now.notes > prev.notes && tab !== 'notes') parts.push(`${now.notes - prev.notes} 条新留言`)
    if (parts.length) notify(parts.join('，'), 'info', 4200)
  }, [pendingNewCount, pickedNewCount, incomingNewCount, unreadNotes, tab, me?.logged_in, notify])

  function switchTab(next: Tab) {
    setTab(next)
    if (next === 'pending') markSeen('pending')
    if (next === 'picked') markSeen('picked')
    if (next === 'groups') markSeen('groups')
  }

  const tabs: { id: Tab; label: string; icon: 'box' | 'check' | 'users' | 'message' | 'link' | 'user'; count?: number }[] = [
    { id: 'pending', label: '待取件', icon: 'box', count: pendingFiltered.length },
    { id: 'picked', label: '已取件', icon: 'check', count: pickedFiltered.length },
    { id: 'groups', label: '我的群组', icon: 'users', count: userGroups.length },
    { id: 'notes', label: '留言', icon: 'message', count: unreadNotes || undefined },
    { id: 'accounts', label: '电商平台', icon: 'link' },
    { id: 'me', label: '我的', icon: 'user' },
  ]

  /* ------------------------------ 登录页 ------------------------------ */
  if (!me?.logged_in) {
    return (
      <div className="flex min-h-dvh items-center justify-center p-4 sm:p-8">
        <div className="grid w-full min-w-0 max-w-4xl overflow-hidden rounded-[28px] border border-slate-200 bg-white shadow-[0_24px_70px_rgba(19,26,38,.08)] lg:grid-cols-[1.05fr_.95fr]">
          <div className="hero hidden flex-col justify-between p-10 lg:flex">
            <div>
              <div className="inline-flex h-11 w-11 items-center justify-center rounded-2xl bg-white/15 ring-1 ring-white/25">
                <Icon name="layers" className="h-6 w-6" />
              </div>
              <h1 className="mt-8 text-3xl font-semibold leading-tight tracking-tight">全家包裹<br />一个页面就够</h1>
              <p className="mt-4 max-w-xs text-sm leading-relaxed text-white/65">聚合淘宝、拼多多、京东的取件码。待取、已取、谁家的，一眼看清。</p>
            </div>
            <div className="space-y-3 text-xs text-white/70">
              <div className="flex items-center gap-2"><Icon name="check" className="h-4 w-4 text-emerald-300" />一人可加入多个家庭组</div>
              <div className="flex items-center gap-2"><Icon name="check" className="h-4 w-4 text-emerald-300" />超时未取自动提醒</div>
              <div className="flex items-center gap-2"><Icon name="check" className="h-4 w-4 text-emerald-300" />扫码或 Cookie 都能绑定</div>
            </div>
          </div>
          <div className="min-w-0 p-5 sm:p-10">
            <div className="flex items-center gap-3 lg:hidden">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-900 text-white"><Icon name="layers" className="h-5 w-5" /></div>
              <div><div className="text-sm font-semibold">取件码 · 家庭聚合</div><div className="text-[11px] text-slate-500">FamilyParcel</div></div>
            </div>
            <div className="mt-8 lg:mt-0">
              <div className="eyebrow">Welcome back</div>
              <h2 className="mt-2 text-2xl font-semibold tracking-tight text-slate-900">登录你的家庭</h2>
              <p className="mt-1.5 text-xs text-slate-500">账号由管理员或组长创建，登录后可绑定自己的平台账号。</p>
            </div>
            <form className="mt-7 space-y-4" onSubmit={e => { e.preventDefault(); void withBusy(doLogin) }}>
              <div>
                <label className="label">账号 id</label>
                <input className="input" value={loginId} onChange={e => setLoginId(e.target.value)}
                  placeholder="请输入账号 id" autoComplete="username" />
              </div>
              <div>
                <label className="label">密码</label>
                <input className="input" type="password" autoComplete="current-password" value={loginPw} onChange={e => setLoginPw(e.target.value)}
                  placeholder="请输入密码" />
              </div>
              <LoginVerification
                challenge={challenge}
                captchaText={captchaText}
                onCaptchaTextChange={setCaptchaText}
                onRefresh={() => loadChallenge()}
                onSlideToken={setSlideToken}
                onSlideFail={() => setSlideToken('')}
              />
              <button type="submit" className="btn btn-accent w-full py-2.5" disabled={busy}>
                登录 <Icon name="arrow" className="h-4 w-4" />
              </button>
              {loginMsg && <p className="text-center text-xs text-rose-600">{loginMsg}</p>}
            </form>

            {me?.register_enabled && (
              <div className="mt-7 border-t border-slate-100 pt-6">
                <button className="text-xs font-medium text-indigo-600" onClick={() => setShowRegister(v => !v)}>
                  {showRegister ? '收起注册' : '管理员已开放注册 · 创建账号'}
                </button>
                {showRegister && (
                  <form className="mt-4 space-y-3" onSubmit={e => e.preventDefault()}>
                    <div><label className="label">账号 id</label><input className="input" value={regId} onChange={e => setRegId(e.target.value)} placeholder="2-24 位小写字母 / 数字 / 下划线" /></div>
                    <div><label className="label">用户名</label><input className="input" value={regName} onChange={e => setRegName(e.target.value)} placeholder="如 爸爸" /></div>
                    <div><label className="label">密码</label><input className="input" type="password" autoComplete="new-password" value={regPw} onChange={e => setRegPw(e.target.value)} placeholder="至少 6 位" /></div>
                    <p className="rounded-xl bg-slate-50 px-3 py-2.5 text-[11px] leading-relaxed text-slate-500">
                      新账号默认不属于任何家庭组。注册后可凭群邀请码入组，或由管理员在后台分配。
                    </p>
                    <button className="btn w-full" disabled={busy} onClick={() => void withBusy(doRegister)}>注册</button>
                  </form>
                )}
              </div>
            )}
            <p className="mt-8 text-center text-[11px] text-slate-400">FamilyParcel · 本地内网使用</p>
          </div>
        </div>
      </div>
    )
  }

  /* ------------------------------ 主界面 ------------------------------ */
  return (
    <div className="min-h-dvh pb-20 sm:pb-0">
      <header className="sticky top-0 z-30 border-b border-slate-200/70 bg-white/80 backdrop-blur-xl">
        <div className="mx-auto flex max-w-5xl items-center gap-3 px-4 py-3 sm:px-6">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-slate-900 text-white"><Icon name="layers" className="h-5 w-5" /></div>
          <div className="min-w-0">
            <h1 className="truncate text-sm font-semibold tracking-tight text-slate-900">取件码 · 家庭聚合</h1>
            <p className="truncate text-[11px] text-slate-500">{today}</p>
          </div>
          <div className="ml-auto flex items-center gap-2">
            {isAdmin && (
              <GroupSwitcher groups={me?.groups || []} value={view} saving={viewSaving} onChange={id => void changeView(id)} />
            )}
            {isAdmin && (
              <a className="top-btn hidden sm:inline-flex" href={ADMIN_URL}>
                <Icon name="settings" className="h-4 w-4" />后台
              </a>
            )}
            <button className="avatar-btn" title="个人设置" aria-label="个人设置" onClick={() => openForm('settings')}>
              <Avatar uid={user?.id} name={user?.username} color={user?.avatar_color} size="sm" />
            </button>
            <button className="icon-btn" title="刷新" onClick={() => void load()}><Icon name="refresh" className="h-4 w-4" /></button>
            <button className="icon-btn" title="退出" onClick={() => void doLogout()}><Icon name="logout" className="h-4 w-4" /></button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-4 pb-24 pt-5 sm:px-6 sm:pb-16">
        {user?.must_change && (
          <div className="mb-5 rounded-2xl border border-amber-200 bg-amber-50/80 p-4 text-sm text-amber-900">
            <div className="flex items-center gap-2 font-semibold"><Icon name="shield" className="h-4 w-4" />首次登录，请先修改默认密码</div>
            <form className="mt-3 flex flex-wrap gap-2" onSubmit={e => e.preventDefault()}>
              <input className="input max-w-[170px]" type="password" autoComplete="current-password" placeholder="原密码" value={mcOld} onChange={e => setMcOld(e.target.value)} />
              <input className="input max-w-[220px]" type="password" autoComplete="new-password" placeholder="新密码（至少 6 位）" value={mcNew} onChange={e => setMcNew(e.target.value)} />
              <button className="btn btn-primary" onClick={() => void changePassword(mcOld, mcNew, () => { setMcOld(''); setMcNew('') })}>修改密码</button>
            </form>
          </div>
        )}

        <section className="hero p-5 sm:p-7">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <div className="text-[11px] font-medium uppercase tracking-[.2em] text-white/50">FamilyParcel</div>
              <h2 className="mt-2 text-2xl font-semibold tracking-tight sm:text-3xl">{greeting}，{user?.username || '家人'}</h2>
              <p className="mt-2 flex items-center gap-1.5 text-xs text-white/60">
                当前查看：<span key={viewLabel} className="fp-fade font-medium text-white/85">{viewLabel}</span>
                {viewSaving && <span className="fp-pulse h-1.5 w-1.5 rounded-full bg-white/70" title="同步中" />}
                <span className="text-white/40">· 看板实时联动</span>
              </p>
            </div>
            <div className="hidden items-center gap-2 rounded-full bg-white/10 px-3 py-1.5 text-[11px] text-white/75 ring-1 ring-white/15 sm:flex">
              <Icon name="sparkle" className="h-3.5 w-3.5" />简约一点，取件更快一点
            </div>
          </div>
          <div className="mt-6 grid grid-cols-2 gap-2.5 sm:grid-cols-4 sm:gap-3">
            {[
              { label: '待取件', value: pending.length, note: '记得取走' },
              { label: '超时未取', value: overdueCount, note: '已提醒' },
              { label: '我的群组', value: userGroups.length, note: '可加入多个' },
              { label: '平台账号', value: visibleAccounts.length, note: '绑定入口' },
            ].map(s => {
              const clickable = s.label === '待取件' || s.label === '超时未取'
              const content = <>
                <div className="num text-2xl font-semibold text-white sm:text-[28px]">{s.value}</div>
                <div className="mt-1 text-[11px] text-white/75">{s.label}</div>
                <div className="mt-0.5 hidden text-[10px] text-white/40 sm:block">{s.note}</div>
              </>
              return clickable
                ? <button key={s.label} className="stat-card p-3 text-left transition hover:brightness-110 sm:p-4" title="点击查看待取件" onClick={() => switchTab('pending')}>
                    {content}
                    {s.label === '超时未取' && s.value > 0 && <span className="absolute right-2 top-2 h-2.5 w-2.5 rounded-full bg-rose-400 ring-2 ring-white/60" />}
                  </button>
                : <div key={s.label} className="stat-card p-3 sm:p-4">{content}</div>
            })}
          </div>
        </section>

        {(overdueCount > 0 || pendingNewCount > 0 || pickedNewCount > 0 || incomingNewCount > 0 || unreadNotes > 0) && (
          <div className="mt-4 flex flex-wrap items-center gap-2 rounded-2xl border border-amber-200 bg-amber-50/80 px-4 py-3 text-xs text-amber-900">
            <Icon name="bell" className="h-4 w-4 shrink-0" />
            <span className="font-medium">有新动态：</span>
            {overdueCount > 0 && (
              <button className="rounded-full bg-rose-500 px-2 py-0.5 font-semibold text-white" onClick={() => switchTab('pending')}>
                {overdueCount} 件超时未取，去取件
              </button>
            )}
            {overdueCount === 0 && pendingNewCount > 0 && (
              <button className="rounded-full bg-indigo-500 px-2 py-0.5 font-semibold text-white" onClick={() => switchTab('pending')}>
                {pendingNewCount} 件新到包裹
              </button>
            )}
            {pickedNewCount > 0 && (
              <button className="rounded-full bg-indigo-500 px-2 py-0.5 font-semibold text-white" onClick={() => switchTab('picked')}>
                {pickedNewCount} 件新归档
              </button>
            )}
            {incomingNewCount > 0 && (
              <button className="rounded-full bg-indigo-500 px-2 py-0.5 font-semibold text-white"
                onClick={() => { switchTab('groups'); openForm('requests') }}>
                {incomingNewCount} 条待我确认
              </button>
            )}
            {unreadNotes > 0 && (
              <button className="rounded-full bg-indigo-500 px-2 py-0.5 font-semibold text-white" onClick={() => switchTab('notes')}>
                {unreadNotes} 条未读留言
              </button>
            )}
          </div>
        )}

        <nav className="mt-5 hidden gap-1 rounded-2xl border border-slate-200/70 bg-white p-1.5 sm:flex">
          {tabs.map(t => (
            <button key={t.id} onClick={() => switchTab(t.id)}
              className={`tab-btn flex-1 ${tab === t.id ? 'tab-btn-active' : ''}`}>
              <Icon name={t.icon} className="h-4 w-4" />{t.label}
              {t.count !== undefined && <span className={`rounded-full px-1.5 py-0.5 text-[10px] ${tab === t.id ? 'bg-white/20' : 'bg-slate-100'}`}>{t.count}</span>}
              {t.id === 'pending' && <AlertDot count={overdueCount} tone="rose" title="超时未取，取件后角标消失" />}
              {t.id === 'pending' && <AlertDot count={pendingNewCount} title="新到包裹" />}
              {t.id === 'picked' && <AlertDot count={pickedNewCount} title="新归档包裹" />}
              {t.id === 'groups' && <AlertDot count={incomingNewCount} title="待我确认的入群申请" />}
            </button>
          ))}
        </nav>

        {(tab === 'pending' || tab === 'picked') && (
          <div className="card mt-5 flex flex-wrap items-center gap-2 p-3">
            <label className="search-field min-w-[220px] flex-1">
              <Icon name="search" className="h-4 w-4 shrink-0 text-slate-400" />
              <input value={packageSearch} onChange={e => setPackageSearch(e.target.value)}
                placeholder="模糊搜索：取件码 / 存放点 / 商品" />
              {packageSearch && (
                <button type="button" className="search-clear" onClick={() => setPackageSearch('')} aria-label="清除搜索">
                  <Icon name="close" className="h-3.5 w-3.5" />
                </button>
              )}
            </label>
            <button className="btn btn-accent py-2 text-xs" onClick={() => openForm('manual')}>
              <Icon name="plus" className="h-3.5 w-3.5" />录入取件码
            </button>
          </div>
        )}

        <div className="mt-5">
          {tab === 'pending' && (
            <div className="rise space-y-3">
              {dataError && <p className="rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-600">{dataError}</p>}
              {pendingFiltered.length === 0
                ? <EmptyState icon="box" title={packageSearch ? '没有匹配的待取包裹' : '当前没有待取包裹'}
                    hint={packageSearch ? '换个取件码、存放点、状态、商品名称或平台试试。' : '新包裹到站后会自动出现在这里。也可以点上方「录入取件码」手动添加。'} />
                : <>{pagedPending.map(i => <PackageCard key={i.hub_key} item={i}
                    groupName={groupName(i.group_id)}
                    canHide={!!user && (isAdmin || i.owner_id === user.id)}
                    onHide={(k, v) => void toggleHidden(k, v)}
                    onLocation={i => openForm('location', { key: i.hub_key, place: i.location || i.station || '' })}
                    onPickupCode={i => openForm('pickup', { key: i.hub_key, code: i.pickup_code_manual || '' })}
                    onPick={pickPackage}
                    onUnpick={unpickPackage}
                    onFollow={k => void packageAction('/api/v1/pick_follow', k)} />)}
                  <Pager page={pendingPageSafe} total={pendingFiltered.length} onChange={setPendingPage} /></>}
            </div>
          )}

          {tab === 'picked' && (
            <div className="rise space-y-3">
              {pickedFiltered.length === 0
                ? <EmptyState icon="check" title={packageSearch ? '没有匹配的已取记录' : '还没有已取记录'}
                    hint={packageSearch ? '换个取件码、存放点、状态、商品名称或平台试试。' : '在「待取件」里点「标记已取」，记录就会出现在这里。'} />
                : <>{pagedPicked.map(i => <PackageCard key={i.hub_key} item={i}
                    groupName={groupName(i.group_id)}
                    canHide={!!user && (isAdmin || i.owner_id === user.id)}
                    onHide={(k, v) => void toggleHidden(k, v)}
                    onLocation={i => openForm('location', { key: i.hub_key, place: i.location || i.station || '' })}
                    onPickupCode={i => openForm('pickup', { key: i.hub_key, code: i.pickup_code_manual || '' })}
                    onPick={pickPackage}
                    onUnpick={unpickPackage}
                    onFollow={k => void packageAction('/api/v1/pick_follow', k)} />)}
                  <Pager page={pickedPageSafe} total={pickedFiltered.length} onChange={setPickedPage} /></>}
            </div>
          )}

          {tab === 'groups' && (
            <div className="rise space-y-4">
              <div className="card p-5 sm:p-6">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="eyebrow">Families</div>
                    <h2 className="mt-1.5 text-lg font-semibold tracking-tight text-slate-900">我的群组</h2>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500">一个人可以加入多个家庭；关闭共享后，你的取件码不会出现在该组看板。</p>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <button className="btn py-1.5 text-xs" onClick={() => openForm('create-group')}>
                      <Icon name="plus" className="h-3.5 w-3.5" />创建群组
                    </button>
                    <button className="btn py-1.5 text-xs" onClick={() => openForm('requests')}>
                      <Icon name="ticket" className="h-3.5 w-3.5" />待我确认
                      {joinRequests.incoming.length > 0 && <AlertDot count={joinRequests.incoming.length} tone={incomingNewCount > 0 ? 'rose' : 'indigo'} title="待我确认的入群申请" />}
                    </button>
                    <button className="btn btn-accent py-1.5 text-xs" onClick={() => openForm('join')}>
                      <Icon name="plus" className="h-3.5 w-3.5" />凭邀请码入组
                    </button>
                  </div>
                </div>
                <div className="mt-5 space-y-2.5">
                  {userGroups.map(g => (
                    <div key={g.id} className="surface p-3.5">
                      <div className="flex items-start gap-3">
                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-indigo-50 text-sm font-semibold text-indigo-600">
                          {g.name.slice(0, 1)}
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-800">
                            <span className="break-words">{g.name}</span>
                            {g.leader_id === user?.id && <span className="badge shrink-0 bg-indigo-50 text-indigo-700"><Icon name="crown" className="mr-1 h-3 w-3" />组长</span>}
                          </div>
                          <div className="mt-0.5 break-words text-[11px] text-slate-400">id: {g.id} · 加入于 {fmtTime(g.joined_at || null)}</div>
                        </div>
                      </div>
                      <div className="mt-3 flex items-center justify-between gap-2 rounded-xl border border-slate-200 px-3 py-2 text-xs text-slate-600">
                        <span className="flex min-w-0 items-center gap-2">
                          <Icon name={g.share_enabled ? 'eye' : 'eyeoff'} className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                          <span className="truncate">共享取件码</span>
                        </span>
                        <Switch label={`共享取件码（${g.name}）`} checked={!!g.share_enabled}
                          onChange={v => void toggleShare(g.id, v)} />
                      </div>
                      <div className="mt-3 flex flex-wrap gap-2 border-t border-slate-100 pt-3">
                        {(isAdmin || (isLeader && g.leader_id === user?.id)) && (
                          <button className="btn py-1.5 text-xs" onClick={() => { setInviteGroup(g.id); openForm('invite', { group: g.id }) }}>
                            <Icon name="ticket" className="h-3.5 w-3.5" />群邀请码
                          </button>
                        )}
                        <button className="btn py-1.5 text-xs" onClick={() => openForm('message', { group: g.id })}>
                          <Icon name="message" className="h-3.5 w-3.5" />留言
                        </button>
                        <button className="btn py-1.5 text-xs" onClick={() => openForm('members', { group: g.id })}>
                          <Icon name="users" className="h-3.5 w-3.5" />查看成员
                        </button>
                        {g.leader_id === user?.id && (
                          <button className="btn py-1.5 text-xs" onClick={() => { setTransferTo(''); openForm('transfer', { group: g.id }) }}>
                            <Icon name="crown" className="h-3.5 w-3.5" />转让组长
                          </button>
                        )}
                        <button className="btn btn-danger py-1.5 text-xs" onClick={() => openForm('leave', { group: g.id })}>
                          退出本组（数据保留）
                        </button>
                      </div>
                    </div>
                  ))}
                  {userGroups.length === 0 && (
                    <div className="py-8 text-center text-xs text-slate-500">
                      还没有加入任何群组。可用邀请码申请加入，或点上方「创建群组」自己建一个。
                    </div>
                  )}
                </div>
              </div>

              {invites.some(inv => inv.kind === 'group') && (
                <div className="card p-5 sm:p-6">
                  <h2 className="text-sm font-semibold text-slate-900">我的群邀请码</h2>
                  <p className="mt-1 text-xs text-slate-500">每 15 分钟过期；重新生成会使旧码立即失效。个人邀请码在「个人中心 → 个人设置」中管理。</p>
                  <div className="mt-4 space-y-2">
                    {invites.filter(inv => inv.kind === 'group').map(inv => (
                      <div key={inv.code} className="surface flex flex-wrap items-center gap-3 p-3">
                        <span className="font-mono text-lg font-semibold tracking-widest text-slate-900">{inv.code}</span>
                        <span className="badge bg-indigo-50 text-indigo-700">群邀请</span>
                        <span className="text-xs text-slate-400">{groupName(inv.group_id)}</span>
                        <span className={`ml-auto text-xs ${inv.seconds_left < 60 ? 'text-rose-600' : 'text-slate-500'}`}>
                          剩余 {Math.floor(inv.seconds_left / 60)}:{String(inv.seconds_left % 60).padStart(2, '0')}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {isLeader && (
                <div className="card p-5 sm:p-6">
                  <div className="flex items-center gap-2 text-sm font-semibold text-slate-900"><Icon name="plus" className="h-4 w-4 text-indigo-600" />添加组员</div>
                  <p className="mt-1 text-xs text-slate-500">新组员登录后可以绑定自己的电商平台账号。查看或移出成员请点上方「查看成员」。</p>
                  <button className="btn btn-accent mt-5 w-full" onClick={() => {
                    setNewMemberId(''); setNewMemberName(''); setNewMemberPw(''); openForm('member')
                  }}>填写添加表单</button>
                </div>
              )}
            </div>
          )}

          {tab === 'notes' && (
            <div className="rise space-y-3">
              <div className="card overflow-hidden">
                <div className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex items-start gap-3">
                    <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500 to-violet-600 text-white shadow-[0_8px_20px_rgba(79,70,229,.22)]">
                      <Icon name="message" className="h-5 w-5" />
                    </div>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-lg font-semibold tracking-tight text-slate-900">组内留言</h2>
                        {unreadNotes > 0 && <span className="badge bg-indigo-50 text-indigo-700">{unreadNotes} 条未读</span>}
                      </div>
                      <p className="mt-1 text-xs leading-relaxed text-slate-500">
                        共 {noteTotal} 条 · 点击留言即可标记已读
                        {noteHiddenTotal > 0 && ` · 已清除 ${noteHiddenTotal} 条显示，后台记录仍保留`}
                      </p>
                    </div>
                  </div>
                  <button className="btn btn-primary h-10 shrink-0"
                    onClick={() => { setMsgTo(''); setMsgText(''); openForm('message') }}>
                    <Icon name="plus" className="h-4 w-4" />写留言
                  </button>
                </div>
                <div className="divider" />
                <div className="flex flex-wrap items-center gap-2 bg-slate-50/60 px-4 py-3">
                  <label className="search-field min-w-[220px] flex-1">
                    <Icon name="search" className="h-4 w-4 shrink-0 text-slate-400" />
                    <input value={noteQuery} onChange={e => searchNotes(e.target.value)}
                      placeholder="模糊搜索：留言 / 发送人 / 分组" />
                    {noteQuery && (
                      <button type="button" className="search-clear" onClick={() => searchNotes('')} aria-label="清除搜索">
                        <Icon name="close" className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </label>
                  <div className="flex flex-wrap items-center gap-2">
                    <button className="btn h-10 py-0 text-xs" disabled={!unreadNotes}
                      title="把当前搜索范围内全部留言标记为已读"
                      onClick={() => void markAllNotesRead()}>
                      <Icon name="check" className="h-3.5 w-3.5" />全部已读
                    </button>
                    <button className="btn h-10 py-0 text-xs" disabled={!visibleNotes.length}
                      onClick={() => setNoteSelected(noteSelected.length === visibleNotes.length ? [] : visibleNotes.map(n => n.id))}>
                      <Icon name={noteSelected.length === visibleNotes.length && visibleNotes.length ? 'close' : 'check'} className="h-3.5 w-3.5" />
                      {noteSelected.length === visibleNotes.length && visibleNotes.length ? '取消全选' : '全选本页'}
                    </button>
                    <button className="btn btn-danger h-10 py-0 text-xs" disabled={!noteTotal}
                      title="只隐藏自己前台的留言显示，后台记录仍保留"
                      onClick={() => void clearAllNotes()}>
                      <Icon name="eyeoff" className="h-3.5 w-3.5" />全部清除
                    </button>
                  </div>
                </div>
                {noteSelected.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2 border-t border-indigo-100 bg-indigo-50/70 px-4 py-2.5">
                    <span className="text-xs font-medium text-indigo-700">已选择 {noteSelected.length} 条留言</span>
                    <div className="ml-auto flex items-center gap-2">
                      <button className="btn h-8 py-0 text-xs" onClick={() => setNoteSelected([])}>取消选择</button>
                      <button className="btn btn-danger h-8 py-0 text-xs" onClick={() => void clearNotes(noteSelected)}>
                        <Icon name="trash" className="h-3.5 w-3.5" />清除所选
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {visibleNotes.length === 0
                ? <EmptyState icon="message" title={noteQuery ? '没有匹配的留言' : '还没有留言'}
                    hint={noteQuery ? '换个关键词试试。' : '给家人留一句提醒，比如「这件帮我拿一下」。'} />
                : <div className="space-y-2.5">
                    {visibleNotes.map(n => {
                      const selected = noteSelected.includes(n.id)
                      return (
                        <div key={n.id} role="button" tabIndex={0}
                          onClick={() => void markNotesRead([n.id])}
                          onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') void markNotesRead([n.id]) }}
                          className={`card group cursor-pointer p-4 transition hover:border-slate-300 hover:shadow-md focus:outline-none focus-visible:ring-4 focus-visible:ring-indigo-500/10 ${
                            selected ? 'border-indigo-300 bg-indigo-50/40'
                              : n.read ? '' : 'border-indigo-200 bg-indigo-50/20'
                          }`}>
                          <div className="flex items-center gap-3">
                            <div className="flex shrink-0 flex-col items-center gap-1.5">
                              <button type="button" aria-label={selected ? '取消选择' : '选择留言'}
                                aria-pressed={selected}
                                onClick={e => {
                                  e.stopPropagation()
                                  setNoteSelected(prev => prev.includes(n.id)
                                    ? prev.filter(id => id !== n.id) : [...prev, n.id])
                                }}
                                onKeyDown={e => e.stopPropagation()}
                                className={`flex h-5 w-5 items-center justify-center rounded-lg border-2 transition ${
                                  selected
                                    ? 'border-indigo-600 bg-indigo-600 text-white shadow-sm'
                                    : 'border-slate-300 bg-white text-transparent hover:border-indigo-400'
                                }`}>
                                <Icon name="check" className="h-3 w-3" />
                              </button>
                              {!n.read && <span className="h-1.5 w-1.5 rounded-full bg-indigo-500" title="未读" />}
                            </div>
                            <Avatar uid={n.from_id} name={n.from} size="md" />
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                                <span className={`text-sm font-semibold ${n.read ? 'text-slate-700' : 'text-slate-900'}`}>{n.from}</span>
                                <Icon name="arrow" className="h-3 w-3 text-slate-300" />
                                <span className="text-xs text-slate-500">{n.to || '全体成员'}</span>
                                <span className={`badge ${n.read ? 'bg-slate-100 text-slate-400' : 'bg-indigo-100 text-indigo-700'}`}>
                                  {n.read ? '已读' : '未读'}
                                </span>
                                <span className="ml-auto text-[11px] tabular-nums text-slate-400">{fmtTime(n.created_at)}</span>
                              </div>
                              <p className={`mt-2 rounded-xl px-3 py-2.5 text-sm leading-6 ${
                                n.read ? 'bg-slate-50/80 text-slate-600' : 'bg-indigo-50/70 font-medium text-slate-800'
                              }`}>{n.text}</p>
                              <div className="mt-2 flex items-center gap-1.5 text-[11px] text-slate-400">
                                <Icon name="home" className="h-3 w-3" />
                                {n.group_name || groupName(n.group_id)}
                              </div>
                            </div>
                          </div>
                        </div>
                      )
                    })}
                  </div>}
              <Pager page={notePage} total={noteTotal} pageSize={NOTE_PAGE_SIZE} onChange={goNotePage} />
            </div>
          )}

          {tab === 'accounts' && (
            <div className="rise space-y-4">
              <div className="card p-5 sm:p-6">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="eyebrow">Connections</div>
                    <h2 className="mt-1.5 text-lg font-semibold tracking-tight text-slate-900">我的电商平台</h2>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500">
                      只列出已绑定的平台，点「添加绑定」选择未绑定的平台；解绑后可重新添加。扫码遇安全验证时改用 Cookie，历史取件记录会保留。
                    </p>
                  </div>
                  <span className="badge bg-slate-100 text-slate-500">
                    {groupedAccounts.length} 位成员 · {visibleAccounts.filter(a => a.bound).length} 个绑定
                  </span>
                </div>
                {accountError && <p className="mt-4 rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-600">{accountError}</p>}
              </div>

              {groupedAccounts.length === 0 && !accountError && (
                <div className="card flex flex-col items-center px-5 py-10 text-center">
                  <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl bg-indigo-50 text-indigo-600"><Icon name="link" className="h-5 w-5" /></div>
                  <div className="text-sm font-semibold text-slate-900">还没有可绑定的平台</div>
                  <p className="mt-2 max-w-sm text-xs leading-relaxed text-slate-500">先点下面的按钮创建你自己的采集账号，成功后会出现淘宝 / 拼多多 / 京东三个入口，绑定、换绑、解绑都由你自己操作。</p>
                  <button className="btn btn-accent mt-5 px-5 py-2 text-xs" onClick={() => void (async () => {
                    try {
                      await post('/api/v1/accounts/self', {})
                      await load()
                    } catch (e: any) { setAccountError(e?.message || '创建失败') }
                  })()}>
                    <Icon name="plus" className="h-3.5 w-3.5" />创建我的绑定账号
                  </button>
                  <p className="mt-3 text-[11px] text-slate-400">如果创建后仍为空，请检查采集器容器是否正常运行。</p>
                </div>
              )}

              {groupedAccounts.map(([account, rows]) => {
                const boundRows = rows.filter(a => a.bound)
                const availableRows = rows.filter(a => !a.bound)
                const displayName = rows[0]?.username || rows[0]?.label || account
                return (
                  <section key={account} className="card overflow-hidden">
                    {/* 成员头部 */}
                    <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 bg-slate-50/60 px-4 py-3.5 sm:px-5">
                      <Avatar uid={account} name={displayName} size="md" />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="truncate text-sm font-semibold text-slate-900">{displayName}</span>
                          <span className="badge bg-indigo-50 text-indigo-700">
                            {rows[0]?.group_names?.length ? rows[0].group_names.join(' / ') : groupName(user?.group_id)}
                          </span>
                        </div>
                        <p className="mt-0.5 truncate text-[11px] text-slate-400">
                          账号名：{rows[0]?.label || '—'} · 账号 id：{account}
                        </p>
                      </div>
                      <span className="badge shrink-0 bg-white text-slate-500 ring-1 ring-slate-200">
                        {boundRows.length} / {rows.length} 已绑定
                      </span>
                    </div>

                    {/* 绑定列表 */}
                    <div className="px-4 py-4 sm:px-5">
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <p className="text-sm font-medium text-slate-800">已绑定的平台</p>
                          <p className="mt-0.5 text-[11px] text-slate-400">共 {boundRows.length} 个 · 同一平台只能绑定一次</p>
                        </div>
                        <button className="btn shrink-0 whitespace-nowrap py-1.5 text-xs" disabled={availableRows.length === 0}
                          onClick={() => setBindPickerFor(account)}>
                          <Icon name="plus" className="h-3.5 w-3.5 shrink-0" />添加绑定
                        </button>
                      </div>

                      {boundRows.length === 0 ? (
                        <div className="mt-3 rounded-2xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-8 text-center">
                          <Icon name="link" className="mx-auto h-6 w-6 text-slate-300" />
                          <p className="mt-2 text-sm text-slate-500">还没有绑定任何平台</p>
                          <p className="mt-1 text-[11px] text-slate-400">点击「添加绑定」选择淘宝、拼多多或京东</p>
                        </div>
                      ) : (
                        <div className="mt-3 space-y-2">
                          {boundRows.map(a => (
                            <div key={`${a.account}-${a.platform}`} className={`rounded-xl border transition ${
                              a.valid === false ? 'border-rose-200 bg-rose-50/20' : 'border-slate-200'
                            }`}>
                              <div className="flex items-center gap-3 p-3.5">
                                <PlatformMark platform={a.platform} size={36} />
                                <div className="min-w-0 flex-1">
                                  <p className="text-sm font-medium text-slate-800">{platformName(a.platform)}</p>
                                  {(a.nickname || a.phone) && (
                                    <p className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-slate-600">
                                      {a.nickname && (
                                        <span className="inline-flex min-w-0 items-center gap-1">
                                          <Icon name="user" className="h-3 w-3 shrink-0 text-slate-400" />
                                          <span className="truncate" title={a.nickname}>{a.nickname}</span>
                                        </span>
                                      )}
                                      {a.phone && (
                                        <span className="inline-flex shrink-0 items-center gap-1 text-slate-500">
                                          <Icon name="phone" className="h-3 w-3 text-slate-400" />
                                          <span>{a.phone}</span>
                                        </span>
                                      )}
                                    </p>
                                  )}
                                  <p className="mt-0.5 truncate text-[11px] text-slate-400">
                                    {a.bound_at ? `绑定于 ${fmtTime(a.bound_at)}` : '登录状态由采集器检测'}
                                  </p>
                                  {!!a.cookie_count && (
                                    <p className="mt-0.5 truncate text-[10px] text-slate-400"
                                      title={a.cookie_preview || a.cookie_names?.join(', ') || ''}>
                                      Cookie {a.cookie_count} 项
                                      {a.key_cookies ? ` · 识别 ${a.key_cookies}` : ''}
                                    </p>
                                  )}
                                  {a.valid === false && (
                                    <p className="mt-1 flex items-start gap-1 text-[11px] font-medium leading-relaxed text-rose-600">
                                      <Icon name="info" className="mt-px h-3.5 w-3.5 shrink-0" />
                                      <span>{a.note || `${platformName(a.platform)}已过期，请重新扫码登录`}</span>
                                    </p>
                                  )}
                                </div>
                                <span className={`badge ${a.valid === false ? 'bg-rose-50 text-rose-600' : 'bg-emerald-50 text-emerald-700'}`}>
                                  {a.valid === false ? '已过期' : '已绑定'}
                                </span>
                              </div>
                              <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 px-3.5 py-2">
                                <button className="btn py-1 text-xs" onClick={() => void startBind(a.account, a.platform)}>
                                  <Icon name="refresh" className="h-3 w-3" />重新扫码
                                </button>
                                <button className="btn py-1 text-xs" onClick={() => openCookie(a.account, a.platform)}>
                                  <Icon name="key" className="h-3 w-3" />Cookie
                                </button>
                                <button className="btn py-1 text-xs" disabled={busy} onClick={() => void rebind(a.account, a.platform)}>
                                  <Icon name="link" className="h-3 w-3" />换绑
                                </button>
                                <button className="btn btn-danger ml-auto py-1 text-xs" onClick={() => openUnbind(a.account, a.platform)}>
                                  <Icon name="trash" className="h-3 w-3" />解绑
                                </button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </section>
                )
              })}
            </div>
          )}

          {tab === 'me' && (
            <div className="rise grid gap-4 lg:grid-cols-2">
              <div className="card p-5 sm:p-6">
                <div className="flex items-center gap-4">
                  <Avatar uid={user?.id} name={user?.username} color={user?.avatar_color} size="lg" />
                  <div>
                    <div className="text-lg font-semibold text-slate-900">{user?.username || '—'}</div>
                    <div className="mt-1 flex items-center gap-2">
                      <span className="badge bg-indigo-50 text-indigo-700">{roleLabel[user?.role || 'user']}</span>
                      <span className="text-xs text-slate-400">{user?.id}</span>
                    </div>
                  </div>
                </div>
                <div className="mt-6 grid gap-2.5 sm:grid-cols-2">
                  <Info label="所在群组" value={`${userGroups.length} 个`} />
                  <Info label="登录角色" value={roleLabel[user?.role || 'user']} />
                  <Info label="绑定入口" value={`${visibleAccounts.length} 个`} />
                  <Info label="组员管理" value={isLeader ? '已开放' : '未开放'} />
                </div>
                <div className="mt-5 flex flex-wrap gap-2 border-t border-slate-100 pt-5">
                  <button className="btn btn-primary py-1.5 text-xs" onClick={() => openForm('settings')}>
                    <Icon name="settings" className="h-3.5 w-3.5" />个人设置
                  </button>
                  <button className="btn btn-danger py-1.5 text-xs" onClick={() => { setDeleteConfirm(''); openForm('delete') }}>申请销户</button>
                </div>
              </div>
              <div className="card p-5 sm:p-6">
                <h2 className="text-sm font-semibold text-slate-900">快捷操作</h2>
                <div className="mt-4 space-y-2">
                  <button className="surface flex w-full items-center gap-3 p-3 text-left text-sm text-slate-700" onClick={() => openForm('requests')}>
                    <Icon name="ticket" className="h-4 w-4 text-indigo-600" />待我确认的入群申请
                    {joinRequests.incoming.length > 0 && <AlertDot count={joinRequests.incoming.length} tone={incomingNewCount > 0 ? 'rose' : 'indigo'} title="待我确认的入群申请" />}
                  </button>
                  <button className="surface flex w-full items-center gap-3 p-3 text-left text-sm text-slate-700" onClick={() => openForm('join')}>
                    <Icon name="ticket" className="h-4 w-4 text-indigo-600" />用邀请码申请加入群组
                  </button>
                  <button className="surface flex w-full items-center gap-3 p-3 text-left text-sm text-slate-700" onClick={() => openForm('create-group')}>
                    <Icon name="plus" className="h-4 w-4 text-indigo-600" />创建自己的群组
                  </button>
                  <button className="surface flex w-full items-center gap-3 p-3 text-left text-sm text-slate-700" onClick={() => switchTab('groups')}>
                    <Icon name="users" className="h-4 w-4 text-indigo-600" />管理我的群组与共享设置
                    {incomingNewCount > 0 && <AlertDot count={incomingNewCount} title="待我确认的入群申请" />}
                  </button>
                  <button className="surface flex w-full items-center gap-3 p-3 text-left text-sm text-slate-700" onClick={() => switchTab('notes')}>
                    <Icon name="message" className="h-4 w-4 text-indigo-600" />查看组内留言
                    {unreadNotes > 0 && <AlertDot count={unreadNotes} title="未读留言" />}
                  </button>
                </div>
                {(!canEditPw || !canEditName) && <p className="mt-5 text-xs text-slate-500">部分修改项由管理员控制开放。</p>}
              </div>
              <div className="card p-5 sm:p-6 lg:col-span-2">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <div className="eyebrow">Personal invite</div>
                    <h2 className="mt-1.5 text-base font-semibold text-slate-900">个人邀请码</h2>
                    <p className="mt-1 text-xs leading-relaxed text-slate-500">
                      无需入组即可生成。把码发给某个群的管理者，对方把你拉进群时需要你确认才会生效。群邀请码仍在「我的群组」中管理。
                    </p>
                  </div>
                  <button className="btn btn-primary py-1.5 text-xs" onClick={() => openForm('personal-invite')}>
                    <Icon name="ticket" className="h-3.5 w-3.5" />生成个人邀请码
                  </button>
                </div>
                {invites.filter(inv => inv.kind === 'personal').length > 0 ? (
                  <div className="mt-4 space-y-2">
                    {invites.filter(inv => inv.kind === 'personal').map(inv => (
                      <div key={inv.code} className="surface flex flex-wrap items-center gap-3 p-3">
                        <span className="font-mono text-lg font-semibold tracking-widest text-slate-900">{inv.code}</span>
                        <span className="badge bg-amber-50 text-amber-700">个人邀请</span>
                        <span className="text-xs text-slate-400">发给群管理者拉你入群</span>
                        <span className={`ml-auto text-xs ${inv.seconds_left < 60 ? 'text-rose-600' : 'text-slate-500'}`}>
                          剩余 {Math.floor(inv.seconds_left / 60)}:{String(inv.seconds_left % 60).padStart(2, '0')}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p className="mt-4 rounded-xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-6 text-center text-xs text-slate-500">
                    当前没有有效的个人邀请码（有效期 15 分钟，重新生成会使旧码失效）。
                  </p>
                )}
              </div>
            </div>
          )}
        </div>

        <footer className="mt-12 flex flex-wrap items-center justify-center gap-2 text-[11px] text-slate-400">
          <button onClick={() => setShowVersion(true)} className="hover:text-slate-700">v{version?.version || '4.0.0'} · 更新记录</button>
          <span>·</span><span>FamilyParcel</span>
        </footer>
      </main>

      {/* 手机底部导航 */}
      <nav className="fixed bottom-0 left-0 right-0 z-40 border-t border-slate-200 bg-white/95 pb-[env(safe-area-inset-bottom)] backdrop-blur-xl sm:hidden">
        <div className="grid" style={{ gridTemplateColumns: `repeat(${tabs.length}, minmax(0, 1fr))` }}>
          {tabs.map(t => {
            const alert = (t.id === 'pending' && (overdueCount > 0 || pendingNewCount > 0))
              || (t.id === 'picked' && pickedNewCount > 0)
              || (t.id === 'groups' && incomingNewCount > 0)
              || (t.id === 'notes' && unreadNotes > 0)
            const urgent = t.id === 'pending' && overdueCount > 0
            return (
              <button key={t.id} onClick={() => switchTab(t.id)}
                className={`flex flex-col items-center gap-1 py-2.5 text-[10px] ${tab === t.id ? 'text-indigo-600' : 'text-slate-400'}`}>
                <span className="relative">
                  <Icon name={t.icon} className="h-5 w-5" />
                  {alert && <span className={`absolute -right-1 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-white ${urgent ? 'bg-rose-500' : 'bg-indigo-500'}`} />}
                </span>
                <span>{t.label}</span>
              </button>
            )
          })}
        </div>
      </nav>

      {qr && (
        <Modal title={`${qr.account} · ${platformName(qr.platform)}`} subtitle="扫码绑定"
          onClose={() => { setQr(null); setAssistOpen(false); scanRef.current++ }}>
          {qr.secure && <p className="rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800">{qr.assist && !qr.url ? '这个平台没有可用的二维码，请用「人工协助验证」在画面里自己登录，或改用 Cookie 导入。' : '跳到了安全验证页。可以打开「人工协助」在画面里自己完成验证，或改用 Cookie 导入。'}</p>}
          {qr.platform === 'jd' && (
            <p className="mt-2 rounded-xl bg-amber-50 px-3 py-2 text-[11px] leading-relaxed text-amber-800">
              京东扫码绑定失败率较高，建议改用 Cookie 登录：用手机浏览器打开 m.jd.com 登录账号后复制 Cookie，再点下方「Cookie 导入」粘贴即可。
            </p>
          )}
          {qr.url ? (
            <div className="flex flex-wrap items-center gap-5">
              <img src={qr.url} alt="登录二维码" className="h-44 w-44 rounded-2xl border border-slate-200 bg-white p-1.5" />
              <div className="text-xs leading-relaxed text-slate-500">
                <p>{qr.message}</p><p className="mt-2">二维码每 15 秒刷新，请用对应平台 App 扫码。</p>
              </div>
            </div>
          ) : <p className="text-xs text-slate-500">{qr.message}</p>}
          <div className="mt-4 flex flex-wrap gap-2">
            {(qr.state === 'waiting' || qr.state === 'running' || qr.secure) && (
              <button className="btn py-1.5 text-xs" onClick={() => {
                setAssistShot(''); setAssistMime('image/jpeg'); setAssistError('')
                setAssistStatus(''); assistTsRef.current = 0; setAssistOpen(true)
              }}>
                <Icon name="eye" className="h-3.5 w-3.5" />人工协助验证
              </button>
            )}
            <button className="btn py-1.5 text-xs" onClick={() => openCookie(qr.account, qr.platform)}>
              <Icon name="key" className="h-3.5 w-3.5" />Cookie 导入
            </button>
          </div>
          {qr.state === 'done' && <button className="btn btn-primary mt-4 w-full" onClick={() => setQr(null)}>完成</button>}
          {qr.state === 'error' && <button className="btn mt-4 w-full" onClick={() => { setQr(null); void startBind(qr.account, qr.platform) }}>重试</button>}
        </Modal>
      )}

      {assistOpen && qr && (
        <Modal title="人工协助验证" subtitle="这是采集器容器里的真实浏览器画面，点画面即可操作" zClass="z-[95]"
          onClose={() => setAssistOpen(false)}>
          <p className="rounded-xl bg-indigo-50 px-3 py-2 text-[11px] leading-relaxed text-indigo-800">
            遇到滑块，按住滑块拖到缺口即可；语音/短信验证码、安全认证，直接在这个画面里点选和输入。
            完成后登录会自动继续。画面每 1.2 秒刷新；你看到的就是平台实际收到的操作。
          </p>
          {qr.platform === 'jd' && (
            <p className="mt-2 rounded-xl bg-amber-50 px-3 py-2 text-[11px] leading-relaxed text-amber-800">
              京东滑块太烦？可点下方「手机验证码登录」切到手机版，输入手机号收短信验证码登录，通常更省事。
            </p>
          )}
          <div className="mt-3 overflow-hidden rounded-xl border border-slate-200 bg-slate-100">
            {assistShot ? (
              <div className="relative">
                <img src={`data:${assistMime};base64,${assistShot}`} alt="采集器浏览器画面"
                  className="block w-full cursor-crosshair touch-none select-none"
                  onLoad={e => {
                    const el = e.currentTarget
                    if (el.naturalWidth && el.naturalWidth !== assistNat.w) {
                      setAssistNat({ w: el.naturalWidth, h: el.naturalHeight })
                    }
                  }}
                  onPointerDown={assistPointerDown}
                  onPointerMove={assistPointerMove}
                  onPointerUp={assistPointerUp}
                  onPointerCancel={() => { dragRef.current.active = false; setAssistTrail([]) }} />
                {assistTrail.length > 1 && assistNat.w > 0 && (
                  <svg className="pointer-events-none absolute inset-0 h-full w-full"
                    viewBox={`0 0 ${assistNat.w} ${assistNat.h}`} preserveAspectRatio="none">
                    <polyline points={assistTrail.map(p => `${p.x},${p.y}`).join(' ')}
                      fill="none" stroke="#6366f1" strokeWidth={Math.max(2, assistNat.w / 300)}
                      strokeLinecap="round" strokeLinejoin="round" opacity="0.85" />
                  </svg>
                )}
                {assistError && <p className="absolute inset-x-2 bottom-2 rounded-lg bg-rose-50/95 px-2 py-1 text-[11px] text-rose-700">{assistError}</p>}
              </div>
            ) : (
              <div className="flex flex-col items-center gap-3 py-16 text-center">
                <span className="h-6 w-6 animate-spin rounded-full border-2 border-indigo-200 border-t-indigo-600" />
                <p className="text-xs text-slate-500">{assistStatus === 'error' ? '采集器画面暂时出错' : '正在连接采集器画面…'}</p>
                {assistError
                  ? <p className="max-w-sm text-[11px] leading-relaxed text-rose-600">{assistError}</p>
                  : <p className="text-[11px] text-slate-400">首次打开浏览器可能需要 10～20 秒，请稍候</p>}
                <button className="btn py-1 text-xs" onClick={() => {
                  setAssistError(''); assistTsRef.current = 0; setAssistRefresh(n => n + 1)
                }}>刷新画面</button>
              </div>
            )}
          </div>
          {assistUrl && <p className="mt-2 truncate text-[11px] text-slate-400" title={assistUrl}>当前页面：{assistUrl}</p>}
          <div className="mt-3 flex gap-2">
            <input className="input flex-1" value={assistText} onChange={e => setAssistText(e.target.value)}
              placeholder="输入验证码 / 账号等内容" onKeyDown={e => { if (e.key === 'Enter' && assistText.trim()) { void assistAction('type', { text: assistText }); setAssistText('') } }} />
            <button className="btn py-2 text-xs" disabled={!assistText.trim()}
              onClick={() => { void assistAction('type', { text: assistText }); setAssistText('') }}>输入</button>
            <button className="btn py-2 text-xs" onClick={() => void assistAction('press', { key: 'Enter' })}>回车</button>
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <button className="btn py-1 text-xs" onClick={() => {
              setAssistError(''); assistTsRef.current = 0; setAssistRefresh(n => n + 1)
            }}>刷新画面</button>
            <button className="btn py-1 text-xs" onClick={() => void assistAction('press', { key: 'Tab' })}>Tab</button>
            <button className="btn py-1 text-xs" onClick={() => void assistAction('scroll', { dy: 400 })}>向下滚动</button>
            <button className="btn py-1 text-xs" onClick={() => void assistAction('scroll', { dy: -400 })}>向上滚动</button>
            <button className="btn py-1 text-xs" onClick={() => void assistAction('press', { key: 'F5' })}>刷新页面</button>
          </div>
          {qr.platform === 'jd' && (
            <div className="mt-2 border-t border-slate-100 pt-2">
              <button className="btn btn-primary w-full py-2 text-xs"
                onClick={() => {
                  setAssistError(''); assistTsRef.current = 0
                  void assistAction('navigate', { target: 'jd-h5' })
                  setAssistRefresh(n => n + 1)
                }}>手机验证码登录（切到京东手机版）</button>
            </div>
          )}
        </Modal>
      )}

      {showVersion && (
        <Modal title="更新记录" onClose={() => setShowVersion(false)}>
          <div className="space-y-4">
            {(version?.changelog || []).map(c => (
              <div key={c.version} className="rounded-xl border border-slate-100 p-3">
                <div className="text-sm font-medium text-slate-900">v{c.version} <span className="ml-1 text-xs font-normal text-slate-400">{c.date}</span></div>
                <p className="mt-1 text-xs leading-relaxed text-slate-600">{c.note}</p>
              </div>
            ))}
          </div>
        </Modal>
      )}

      {notifyPickerOpen && (
        <Modal title="添加通知方式" subtitle="选择一种渠道，同一种渠道只能添加一次" zClass="z-[90]" onClose={() => setNotifyPickerOpen(false)}>
          {availableChannels.length === 0 ? (
            <p className="py-8 text-center text-sm text-slate-500">所有通知方式都已添加。</p>
          ) : (
            <div className="space-y-2">
              {availableChannels.map(ch => (
                <button key={ch.id} className="flex w-full items-center gap-3 rounded-xl border border-slate-200 p-3 text-left transition hover:border-indigo-300 hover:bg-indigo-50/30"
                  onClick={() => {
                    setNotifyPickerOpen(false)
                    setNotifyDraft('')
                    setNotifyEditing(ch.id)
                  }}>
                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-slate-100 text-sm font-semibold text-slate-600">
                    {ch.label.slice(0, 1)}
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium text-slate-800">{ch.label}</p>
                    <p className="mt-0.5 truncate text-[11px] text-slate-400">{ch.hint}</p>
                  </div>
                  <Icon name="plus" className="h-4 w-4 shrink-0 text-slate-400" />
                </button>
              ))}
            </div>
          )}
        </Modal>
      )}

      {bindPickerFor && (
        <Modal title="添加平台绑定" subtitle="选择未绑定的平台，绑定后会出现在列表里；解绑后可重新添加"
          zClass="z-[90]" onClose={() => setBindPickerFor('')}>
          {(() => {
            const rows = groupedAccounts.find(([id]) => id === bindPickerFor)?.[1] || []
            const available = rows.filter(a => !a.bound)
            return available.length === 0 ? (
              <p className="py-8 text-center text-sm text-slate-500">所有平台都已绑定，无需添加。</p>
            ) : (
              <div className="space-y-2">
                {available.map(a => (
                  <div key={`${a.account}-${a.platform}`}
                    className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 p-3 transition hover:border-indigo-300">
                    <PlatformMark platform={a.platform} size={34} />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium text-slate-800">{platformName(a.platform)}</p>
                      <p className="mt-0.5 truncate text-[11px] text-slate-400">
                        {a.platform === 'jd' ? '京东扫码失败率较高，建议用 Cookie 导入' : '扫码遇安全验证时，可改用 Cookie 导入'}
                      </p>
                    </div>
                    <button className="btn py-1.5 text-xs" onClick={() => { setBindPickerFor(''); void startBind(a.account, a.platform) }}>
                      <Icon name="link" className="h-3.5 w-3.5" />扫码绑定
                    </button>
                    <button className="btn py-1.5 text-xs" onClick={() => { setBindPickerFor(''); openCookie(a.account, a.platform) }}>
                      <Icon name="key" className="h-3.5 w-3.5" />Cookie
                    </button>
                  </div>
                ))}
              </div>
            )
          })()}
        </Modal>
      )}

      {formKind && (
        <FormPage onClose={closeForm}
          title={({ cookie: 'Cookie 导入', join: '凭邀请码入组', invite: '生成群邀请码', 'personal-invite': '生成个人邀请码', requests: '入群申请确认', 'create-group': '创建群组', message: '写留言',
            settings: '个人设置', notify: '提醒设置', profile: '资料与密码', member: '添加组员', members: '群组成员', transfer: '转让组长',
            leave: '退出群组', delete: '申请销户', unbind: '解除平台绑定', manual: '录入取件码',
            location: '修改存放点', pickup: '填写取件码' } as Record<string, string>)[formKind] || '表单'}
          subtitle={formKind === 'settings'
            ? '账号资料与通知偏好都在这里管理'
            : formKind === 'cookie' ? `${formParams.get('account')} · ${platformName(formParams.get('platform'))}` : undefined}>
          <div className="space-y-5">
            {formKind === 'cookie' && (
              <>
                <p className="rounded-xl bg-slate-50 px-3 py-2.5 text-xs leading-relaxed text-slate-500">
                  在电脑浏览器登录对应平台，按 F12 → Network → 任选一条请求，把请求头里完整的 Cookie 复制进来。
                </p>
                {(() => {
                  const cur = accounts.find(a =>
                    a.account === formParams.get('account') && a.platform === formParams.get('platform'))
                  if (!cur?.cookie_count) return null
                  return (
                    <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 px-3 py-2.5">
                      <p className="text-xs font-medium text-emerald-800">
                        当前已识别 {cur.cookie_count} 项 Cookie
                        {cur.key_cookies ? `（关键项：${cur.key_cookies}）` : ''}
                      </p>
                      <p className="mt-1 break-all font-mono text-[11px] leading-relaxed text-slate-500"
                        title={cur.cookie_names?.join(', ') || ''}>
                        {cur.cookie_preview || cur.cookie_names?.join(', ')}
                      </p>
                      <p className="mt-1 text-[10px] text-slate-400">出于安全考虑，Cookie 值只显示脱敏前缀；重新粘贴会覆盖当前登录态。</p>
                    </div>
                  )
                })()}
                <Field label="Cookie 内容">
                  <textarea className="input font-mono text-xs" rows={6} value={cookieText}
                    onChange={e => setCookieText(e.target.value)} placeholder="name=value; name2=value2; ..." />
                </Field>
                <button className="btn btn-accent w-full" onClick={() => void saveCookie()}>保存并验证</button>
                {cookieMsg && <p className="text-xs text-slate-600">{cookieMsg}</p>}
              </>
            )}

            {formKind === 'unbind' && (
              <>
                <p className="rounded-xl bg-rose-50 px-3 py-2.5 text-xs leading-relaxed text-rose-700">
                  将解除 <b>{formParams.get('account')} · {platformName(formParams.get('platform'))}</b> 的登录态，
                  解绑后不再自动抓取该平台取件码。<b>历史取件记录会保留</b>，随时可以重新绑定。
                </p>
                <button className="btn w-full bg-rose-600 text-white hover:bg-rose-700" disabled={busy}
                  onClick={() => void saveUnbind(closeForm)}>确认解绑</button>
                <button className="btn w-full" onClick={closeForm}>取消</button>
              </>
            )}

            {formKind === 'manual' && (
              <>
                <Field label="电商平台" hint="必选；没有对应的平台时选「其他」。">
                  <select className="input" value={manualPlatform} onChange={e => setManualPlatform(e.target.value)}>
                    {manualPlatforms.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </Field>
                <Field label="取件码">
                  <input className="input font-mono tracking-widest" value={manualCode}
                    onChange={e => setManualCode(e.target.value)} placeholder="请输入取件码" maxLength={64} />
                </Field>
                <Field label="商品名称（选填）">
                  <input className="input" value={manualGoods} onChange={e => setManualGoods(e.target.value)}
                    placeholder="例如：日用品一箱" maxLength={200} />
                </Field>
                <Field label="存放点（选填）" hint="例如：菜鸟驿站(幸福小区店)、王记超市、东门取件点。">
                  <input className="input" value={manualLocation} onChange={e => setManualLocation(e.target.value)}
                    placeholder="例如：幸福小区菜鸟驿站" maxLength={120} />
                </Field>
                {(isAdmin ? (me?.groups || []) : userGroups).length > 0 && (
                  <Field label="录入到哪个组">
                    <select className="input" value={manualGroup} onChange={e => setManualGroup(e.target.value)}>
                      {(isAdmin ? (me?.groups || []) : userGroups).map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                    </select>
                  </Field>
                )}
                <button className="btn btn-accent w-full" disabled={busy} onClick={() => void sendManual()}>
                  保存取件码
                </button>
              </>
            )}

            {formKind === 'location' && (
              <>
                <p className="rounded-xl bg-slate-50 px-3 py-2.5 text-xs leading-relaxed text-slate-600">
                  自动识别不准时可以在这里改成实际存放位置，保存后看板与提醒都会同步。
                </p>
                <Field label="存放点" hint="支持菜鸟驿站、菜鸟裹裹、超市、便利店、取件点、代收点、快递柜等。">
                  <input className="input" value={locationDraft} onChange={e => setLocationDraft(e.target.value)}
                    placeholder="例如：幸福小区东门王记超市" maxLength={120} />
                </Field>
                <button className="btn btn-accent w-full" disabled={busy} onClick={() => void saveLocation()}>
                  保存存放点
                </button>
              </>
            )}

            {formKind === 'pickup' && (
              <>
                <p className="rounded-xl bg-slate-50 px-3 py-2.5 text-xs leading-relaxed text-slate-600">
                  平台还没扫到取件码时可以先手动填写。之后采集器扫到真实取件码会自动替换；
                  一直扫不到，就继续用你填的这个。
                </p>
                <Field label="取件码" hint="数字、字母或驿站常见格式均可，最长 64 个字符。">
                  <input className="input font-mono tracking-widest" value={pickupDraft}
                    onChange={e => setPickupDraft(e.target.value)}
                    placeholder="例如：3-2-108" maxLength={64} />
                </Field>
                <div className="flex gap-2">
                  <button className="btn btn-accent flex-1" disabled={busy} onClick={() => void savePickupCode()}>
                    保存取件码
                  </button>
                  {pickupDraft.trim() && (
                    <button className="btn" disabled={busy} onClick={() => void clearPickupCode()}>
                      清除手动填写
                    </button>
                  )}
                </div>
              </>
            )}

            {formKind === 'join' && (
              <>
                <p className="rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-relaxed text-indigo-800">
                  群邀请码：填码后提交申请，等待群方确认。个人邀请码：由群方使用，填对方给你的码并选择你的群组，等待对方本人确认。有效期 15 分钟。
                </p>
                <Field label="邀请码">
                  <input className="input font-mono uppercase tracking-widest" value={joinCode}
                    onChange={e => setJoinCode(e.target.value)} placeholder="如 A1B2C3D4" />
                </Field>
                {userGroups.length > 0 && (
                  <Field label="我的群组（个人邀请码拉人时必填）"
                    hint="填群邀请码时可留空；填个人邀请码时选择要把对方拉进哪个群。">
                    <select className="input" value={pullGroup} onChange={e => setPullGroup(e.target.value)}>
                      <option value="">不选择</option>
                      {userGroups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                    </select>
                  </Field>
                )}
                <button className="btn btn-accent w-full" onClick={() => void requestJoin()}>提交申请</button>
              </>
            )}

            {formKind === 'requests' && (
              <>
                <p className="rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-relaxed text-indigo-800">
                  需要你确认的申请：群方确认别人入群、或个人确认别人拉你入群。确认后才会真正加入。
                </p>
                <div className="space-y-2">
                  {joinRequests.incoming.map(req => (
                    <div key={req.id} className="surface p-3">
                      <div className="text-sm text-slate-800">{req.text}</div>
                      <div className="mt-1 text-[11px] text-slate-400">
                        {req.kind === 'apply' ? '对方申请加入你的群' : '对方想把你拉入群组'} · {fmtTime(req.created_at || null)}
                      </div>
                      <div className="mt-3 flex gap-2">
                        <button className="btn btn-primary py-1.5 text-xs" onClick={() => void resolveRequest(req, true)}>确认同意</button>
                        <button className="btn py-1.5 text-xs" onClick={() => void resolveRequest(req, false)}>拒绝</button>
                      </div>
                    </div>
                  ))}
                  {joinRequests.incoming.length === 0 && (
                    <p className="rounded-xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-6 text-center text-xs text-slate-500">
                      没有需要你确认的申请。
                    </p>
                  )}
                </div>
                {joinRequests.outgoing.length > 0 && (
                  <div className="mt-5 border-t border-slate-100 pt-4">
                    <h3 className="text-xs font-semibold text-slate-700">我发起的申请（等待对方确认）</h3>
                    <div className="mt-2 space-y-2">
                      {joinRequests.outgoing.map(req => (
                        <div key={req.id} className="surface flex items-center gap-2 p-3 text-xs text-slate-600">
                          <span className="badge bg-amber-50 text-amber-700">待确认</span>
                          <span>{req.text}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}

            {formKind === 'create-group' && (
              <>
                <p className="rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-relaxed text-indigo-800">
                  创建群组后你自动成为组长。ID 只能用 2-24 位小写字母、数字或下划线，创建后不可修改。
                </p>
                <Field label="群组 ID" hint="例如 home、my_family，唯一不可重复。">
                  <input className="input" value={newGroupId} onChange={e => setNewGroupId(e.target.value)} placeholder="my_family" />
                </Field>
                <Field label="群组名称">
                  <input className="input" value={newGroupName} onChange={e => setNewGroupName(e.target.value)} placeholder="我的家" />
                </Field>
                <button className="btn btn-accent w-full" onClick={() => void createGroup()}>创建群组并成为组长</button>
              </>
            )}

            {formKind === 'invite' && (
              <>
                <p className="rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-relaxed text-indigo-800">
                  群邀请码由已获授权的组长或管理员生成。对方凭码提交申请后，需要你或其他群成员在「待我确认」里点同意，才会真正加入。
                </p>
                <Field label="所属群组">
                  <select className="input" value={inviteGroup} onChange={e => setInviteGroup(e.target.value)}>
                    <option value="">请选择群组</option>
                    {(isAdmin ? (me?.groups || []) : userGroups).map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                  </select>
                </Field>
                <button className="btn btn-accent w-full" onClick={() => void createInvite('group', inviteGroup)}>生成群邀请码（旧码立即失效）</button>
                <div className="space-y-2 border-t border-slate-100 pt-4">
                  {invites.filter(inv => inv.kind === 'group').map(inv => (
                    <div key={inv.code} className="surface flex flex-wrap items-center gap-3 p-3">
                      <span className="font-mono text-lg font-semibold tracking-widest">{inv.code}</span>
                      <span className="badge bg-indigo-50 text-indigo-700">群邀请</span>
                      <span className="ml-auto text-xs text-slate-500">剩余 {Math.floor(inv.seconds_left / 60)}:{String(inv.seconds_left % 60).padStart(2, '0')}</span>
                    </div>
                  ))}
                  {invites.filter(inv => inv.kind === 'group').length === 0 && <p className="text-xs text-slate-500">当前没有有效的群邀请码。</p>}
                </div>
              </>
            )}

            {formKind === 'personal-invite' && (
              <>
                <p className="rounded-xl bg-amber-50 px-3 py-2.5 text-xs leading-relaxed text-amber-800">
                  任何人都能生成个人邀请码，无需先加入群组。把码发给某个群的管理者，对方选择把你拉进他的群后，会等你在这里确认才会真正加入。
                </p>
                <button className="btn btn-accent w-full" onClick={() => void createInvite('personal', '')}>生成个人邀请码（旧码立即失效）</button>
                <div className="space-y-2 border-t border-slate-100 pt-4">
                  {invites.filter(inv => inv.kind === 'personal').map(inv => (
                    <div key={inv.code} className="surface flex flex-wrap items-center gap-3 p-3">
                      <span className="font-mono text-lg font-semibold tracking-widest">{inv.code}</span>
                      <span className="badge bg-amber-50 text-amber-700">个人邀请</span>
                      <span className="ml-auto text-xs text-slate-500">剩余 {Math.floor(inv.seconds_left / 60)}:{String(inv.seconds_left % 60).padStart(2, '0')}</span>
                    </div>
                  ))}
                  {invites.filter(inv => inv.kind === 'personal').length === 0 && <p className="text-xs text-slate-500">当前没有有效的个人邀请码。</p>}
                </div>
              </>
            )}

            {formKind === 'message' && (
              <>
                <Field label="发到哪个组">
                  <select className="input" value={msgGroup} onChange={e => chooseMessageGroup(e.target.value)}>
                    {writeGroups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                  </select>
                </Field>
                <Field label="接收人">
                  <select className="input" value={msgTo} onChange={e => setMsgTo(e.target.value)}>
                    <option value="">全体成员</option>
                    {groupMembers.filter(m => m.id !== user?.id).map(m => (
                      <option key={m.id} value={m.id}>{m.username}（{m.id}）</option>
                    ))}
                  </select>
                </Field>
                <Field label="留言内容">
                  <textarea className="input" rows={4} maxLength={500} value={msgText}
                    onChange={e => setMsgText(e.target.value)} placeholder="例如：这件帮我拿一下，谢谢" />
                </Field>
                <button className="btn btn-accent w-full" onClick={() => void sendNote()}>发送留言</button>
              </>
            )}

            {(formKind === 'settings' || formKind === 'profile' || formKind === 'notify') && (
              <div className="space-y-7">
                <section>
                  <div className="eyebrow">Avatar</div>
                  <h3 className="mt-1 text-base font-semibold text-slate-900">个人头像</h3>
                  <p className="mt-1 text-xs leading-relaxed text-slate-500">
                    未上传时使用昵称首字生成头像，注册时会随机分配底色；没有昵称时显示默认头像。
                  </p>
                  <div className="mt-4 flex flex-wrap items-center gap-4 rounded-2xl border border-slate-200 bg-slate-50/60 p-4">
                    <Avatar uid={user?.id} name={user?.username} color={user?.avatar_color} size="lg" />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium text-slate-800">{user?.username || user?.id || '未命名成员'}</p>
                      <p className="mt-0.5 text-[11px] text-slate-400">
                        {user?.has_avatar ? '已上传自定义头像' : '当前使用默认头像'} · 支持 PNG / JPG / WebP / GIF，最大 2 MB
                      </p>
                      <div className="mt-3 flex flex-wrap gap-2">
                        <label className={`btn btn-primary cursor-pointer ${avatarBusy ? 'pointer-events-none opacity-50' : ''}`}>
                          <Icon name="pencil" className="h-3.5 w-3.5" />{avatarBusy ? '上传中…' : '上传头像'}
                          <input type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden"
                            disabled={avatarBusy}
                            onChange={e => { void uploadAvatar(e.target.files?.[0]); e.target.value = '' }} />
                        </label>
                        <button className="btn" disabled={avatarBusy || !user?.has_avatar}
                          onClick={() => void resetAvatar()}>恢复默认</button>
                      </div>
                    </div>
                  </div>
                </section>

                <section className="border-t border-slate-100 pt-6">
                  <div className="flex items-center justify-between gap-3">
                    <div>
                      <div className="eyebrow">Account</div>
                      <h3 className="mt-1 text-base font-semibold text-slate-900">账号资料</h3>
                    </div>
                    <span className="badge bg-slate-100 text-slate-500">{user?.id || '—'}</span>
                  </div>
                  <div className="mt-4 grid gap-2 sm:grid-cols-2">
                    <Info label="昵称" value={user?.username || '—'} />
                    <Info label="角色" value={roleLabel[user?.role || 'user']} />
                    <Info label="所在群组" value={`${userGroups.length} 个`} />
                    <Info label="平台入口" value={`${visibleAccounts.length} 个`} />
                  </div>
                  <div className="mt-5 space-y-4 border-t border-slate-100 pt-5">
                    <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                          <p className="text-sm font-medium text-slate-800">个人邀请码</p>
                          <p className="mt-0.5 text-[11px] text-slate-400">邀请第二位家人加入你的家庭组；群邀请码在「我的群组」中。</p>
                        </div>
                        <button className="btn py-1.5 text-xs" onClick={() => openForm('personal-invite')}>
                          <Icon name="ticket" className="h-3.5 w-3.5" />管理
                        </button>
                      </div>
                    </div>
                    {canEditName ? (
                      <Field label="修改昵称" hint="修改后的昵称会同步到留言和平台账号列表。">
                        <div className="flex gap-2">
                          <input className="input" value={meName} onChange={e => setMeName(e.target.value)} placeholder="输入新昵称" />
                          <button className="btn btn-primary shrink-0" onClick={() => void changeUsername()}>保存</button>
                        </div>
                      </Field>
                    ) : (
                      <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3 text-xs text-slate-500">
                        昵称修改当前由管理员锁定，需要开放请联系管理员。
                      </div>
                    )}
                    {canEditPw ? (
                      <Field label="修改密码" hint="新密码至少 6 位；修改后其他设备需要重新登录。">
                        <div className="grid gap-2 sm:grid-cols-2">
                          <input className="input" type="password" autoComplete="current-password" placeholder="原密码"
                            value={meOld} onChange={e => setMeOld(e.target.value)} />
                          <input className="input" type="password" autoComplete="new-password" placeholder="新密码（至少 6 位）"
                            value={meNew} onChange={e => setMeNew(e.target.value)} />
                        </div>
                        <button className="btn btn-primary mt-2 w-full"
                          onClick={() => void changePassword(meOld, meNew, () => { setMeOld(''); setMeNew('') })}>确认修改密码</button>
                      </Field>
                    ) : (
                      <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3 text-xs text-slate-500">
                        密码修改当前由管理员锁定，需要开放请联系管理员。
                      </div>
                    )}
                  </div>
                </section>

                <section className="border-t border-slate-100 pt-6">
                  <div className="eyebrow">Notifications</div>
                  <h3 className="mt-1 text-base font-semibold text-slate-900">个人通知</h3>
                  <p className="mt-1 text-xs leading-relaxed text-slate-500">
                    先添加并测试每个渠道，通知只发给你自己填写的目标。同一种渠道只能添加一次，删除后可重新添加。
                  </p>
                  <div className="mt-4 space-y-3">
                    <div className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 p-3.5">
                      <div>
                        <p className="text-sm font-medium text-slate-800">只在超时后提醒</p>
                        <p className="mt-0.5 text-[11px] text-slate-400">关闭后新到件、派送中也会提醒</p>
                      </div>
                      <Switch label="只在取件码超时后提醒" checked={!!notifyPrefs.overdue_only}
                        onChange={v => setNotifyPrefs({ ...notifyPrefs, overdue_only: v })} />
                    </div>

                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <p className="text-sm font-medium text-slate-800">已添加的通知方式</p>
                        <p className="mt-0.5 text-[11px] text-slate-400">共 {configuredChannels.length} 个</p>
                      </div>
                      <button className="btn py-1.5 text-xs" disabled={availableChannels.length === 0}
                        onClick={() => setNotifyPickerOpen(true)}>
                        <Icon name="plus" className="h-3.5 w-3.5" />添加通知方式
                      </button>
                    </div>

                    {configuredChannels.length === 0 ? (
                      <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-8 text-center">
                        <Icon name="bell" className="mx-auto h-6 w-6 text-slate-300" />
                        <p className="mt-2 text-sm text-slate-500">还没有添加任何通知方式</p>
                        <p className="mt-1 text-[11px] text-slate-400">点击「添加通知方式」选择 Bark、邮箱、Telegram 等</p>
                      </div>
                    ) : configuredChannels.map(ch => (
                      <div key={ch.id} className={`rounded-xl border transition ${
                        notifyPrefs[ch.id].enabled ? 'border-indigo-200 bg-indigo-50/20' : 'border-slate-200'
                      }`}>
                        <div className="flex items-center gap-3 p-3.5">
                          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-white text-sm font-semibold text-indigo-600 ring-1 ring-slate-200">
                            {ch.label.slice(0, 1)}
                          </div>
                          <div className="min-w-0 flex-1">
                            <p className="text-sm font-medium text-slate-800">{ch.label}</p>
                            <p className="mt-0.5 truncate text-[11px] text-slate-400" title={notifyPrefs[ch.id].target}>
                              {notifyPrefs[ch.id].target}
                            </p>
                          </div>
                          <Switch label={`${ch.label} 提醒`} checked={!!notifyPrefs[ch.id].enabled}
                            onChange={v => void toggleNotifyChannel(ch.id, v)} />
                        </div>
                        {notifyEditing === ch.id ? (
                          <div className="border-t border-slate-200/70 p-3.5">
                            <p className="mb-2 text-[11px] text-slate-400">{ch.hint}</p>
                            <input className="input" value={notifyDraft} placeholder={ch.placeholder}
                              onChange={e => setNotifyDraft(e.target.value)} />
                            <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                              <button className="btn py-1.5 text-xs"
                                disabled={notifyTesting === ch.id || !notifyDraft.trim()}
                                onClick={() => void testNotifyChannel(ch.id, notifyDraft)}>
                                {notifyTesting === ch.id ? '测试中…' : '发送测试'}
                              </button>
                              <div className="flex gap-2">
                                <button className="btn py-1.5 text-xs" onClick={() => { setNotifyEditing(''); setNotifyDraft('') }}>取消</button>
                                <button className="btn btn-primary py-1.5 text-xs" onClick={() => void saveNotifyChannel(ch.id)}>保存</button>
                              </div>
                            </div>
                          </div>
                        ) : (
                          <div className="flex flex-wrap items-center gap-2 border-t border-slate-200/70 px-3.5 py-2">
                            <button className="btn py-1 text-xs" onClick={() => openNotifyEditor(ch.id)}>
                              <Icon name="pencil" className="h-3 w-3" />编辑
                            </button>
                            <button className="btn py-1 text-xs"
                              disabled={notifyTesting === ch.id}
                              onClick={() => void testNotifyChannel(ch.id, notifyPrefs[ch.id].target)}>
                              {notifyTesting === ch.id ? '测试中…' : '发送测试'}
                            </button>
                            <button className="btn btn-danger ml-auto py-1 text-xs" onClick={() => void removeNotifyChannel(ch.id)}>
                              <Icon name="trash" className="h-3 w-3" />删除
                            </button>
                          </div>
                        )}
                      </div>
                    ))}

                    <div className="flex flex-wrap gap-2 pt-1">
                      <button className="btn flex-1" onClick={() => void saveNotify()}>保存超时设置</button>
                      <button className="btn flex-1" onClick={async () => {
                        try { const j: any = await post('/api/v1/me/notify/test'); notify(j.message || '测试已发送') }
                        catch (e: any) { notify(`失败：${e.message}`, 'error') }
                      }}>测试全部已启用渠道</button>
                    </div>
                  </div>
                </section>
              </div>
            )}

            {formKind === 'members' && (() => {
              const gid = formParams.get('group') || membersGroup
              const group = userGroups.find(g => g.id === gid)
              const canRemove = isAdmin || group?.leader_id === user?.id
              const shown = groupMembersFor === gid ? groupMembers : []
              return (
                <>
                  <p className="rounded-xl bg-indigo-50 px-3 py-2.5 text-xs leading-relaxed text-indigo-800">
                    「{group?.name || gid}」当前共有 {shown.length} 位成员。普通成员只能查看；组长可剔除组员，剔除后对方数据不再在本组显示，但取件记录不会被删除，仍保留在对方个人空间。
                  </p>
                  <div className="space-y-2">
                    {shown.map(m => (
                      <div key={m.id} className="surface flex flex-wrap items-center gap-2.5 p-3 text-xs text-slate-600">
                        <Avatar uid={m.id} name={m.username || m.id} size="sm" />
                        <span className="font-medium text-slate-800">{m.username || m.id}</span>
                        <span className="badge bg-slate-100 text-slate-600">{m.id}</span>
                        <span className="badge bg-indigo-50 text-indigo-700">{roleLabel[m.role] || m.role}</span>
                        {m.id === user?.id && <span className="badge bg-emerald-50 text-emerald-700">我</span>}
                        <span className="text-slate-400">{m.share_enabled ? '共享取件码' : '已关闭共享'}</span>
                        {canRemove && m.id !== user?.id && m.role !== 'leader' && m.role !== 'admin' && (
                          <button className="btn btn-danger ml-auto py-1 text-[11px]"
                            onClick={() => void removeGroupMember(gid, m.id, m.username || m.id)}>
                            剔除
                          </button>
                        )}
                      </div>
                    ))}
                    {shown.length === 0 && (
                      <p className="rounded-xl border border-dashed border-slate-300 bg-slate-50/60 px-4 py-6 text-center text-xs text-slate-500">
                        暂无成员数据，请稍后重试。
                      </p>
                    )}
                  </div>
                </>
              )
            })()}

            {formKind === 'member' && (
              <form className="space-y-4" onSubmit={e => e.preventDefault()}>
                <Field label="账号 id"><input className="input" value={newMemberId} onChange={e => setNewMemberId(e.target.value)} placeholder="2-24 位小写字母 / 数字 / 下划线" /></Field>
                <Field label="用户名"><input className="input" value={newMemberName} onChange={e => setNewMemberName(e.target.value)} placeholder="如 妈妈" /></Field>
                <Field label="初始密码"><input className="input" type="password" autoComplete="new-password" value={newMemberPw} onChange={e => setNewMemberPw(e.target.value)} placeholder="至少 6 位" /></Field>
                <button className="btn btn-accent w-full" onClick={() => void addMember()}>添加组员</button>
              </form>
            )}

            {formKind === 'transfer' && (() => {
              const candidates = groupMembers.filter(m => m.id !== user?.id && m.role !== 'admin' && !m.disabled)
              const loading = groupMembersFor !== (formParams.get('group') || '')
              return (
                <>
                  <p className="text-xs leading-relaxed text-slate-500">转让后你会自动降为普通成员。组内没有其他可接任的成员时不能转让。</p>
                  <Field label="新组长">
                    <select className="input" value={transferTo} onChange={e => setTransferTo(e.target.value)}>
                      <option value="">请选择本组成员</option>
                      {candidates.map(m => <option key={m.id} value={m.id}>{m.username}（{m.id}）</option>)}
                    </select>
                  </Field>
                  {loading && <p className="text-xs text-slate-400">正在加载本组成员…</p>}
                  {!loading && candidates.length === 0 && (
                    <p className="rounded-xl bg-amber-50 px-3 py-2 text-xs text-amber-800">
                      本组暂无可接任的成员，无法转让。请先邀请其他成员加入。
                    </p>
                  )}
                  <button className="btn btn-accent w-full" disabled={loading || !transferTo}
                    onClick={() => void transferGroup(formParams.get('group') || '')}>确认转让</button>
                </>
              )
            })()}

            {formKind === 'leave' && (
              <>
                <p className="rounded-xl bg-amber-50 px-3 py-2.5 text-xs leading-relaxed text-amber-800">
                  退出后不再看到该组的取件码，但取件记录会保留。若你是组长且组内还有成员，需要先把组长转让给别人。
                </p>
                <button className="btn btn-danger w-full" onClick={() => void leaveGroup(formParams.get('group') || '')}>确认退出该组</button>
              </>
            )}

            {formKind === 'delete' && (
              <>
                <p className="rounded-xl bg-rose-50 px-3 py-2.5 text-xs leading-relaxed text-rose-700">
                  此操作不可撤销：账号、会话、邀请码，以及属于你的全部取件记录都会从数据库中彻底删除。若只是不想看某组数据，请改用「退出群组」。
                </p>
                <Field label="输入 DELETE 确认">
                  <input className="input" value={deleteConfirm} onChange={e => setDeleteConfirm(e.target.value)} placeholder="DELETE" />
                </Field>
                <button className="btn btn-danger w-full" onClick={() => void deleteAccount()}>彻底删除我的账号与数据</button>
              </>
            )}
          </div>
        </FormPage>
      )}

      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}

function Info({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-slate-50 p-3">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className="mt-1 text-sm font-medium text-slate-900">{value}</div>
    </div>
  )
}
