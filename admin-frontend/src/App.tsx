import { useCallback, useEffect, useRef, useState } from 'react'
import Icon from './components/Icon'
import { LoginVerification } from './components/LoginVerification'
import { api, fmtTime, post, FRONTEND_URL } from './lib/api'

type Tab = 'overview' | 'groups' | 'users' | 'notes' | 'accounts' | 'logs'
type Group = { id: string; name: string; leader_id?: string; leader_can_invite?: boolean; member_count?: number }
type AdminUser = {
  id: string; username: string; role: 'admin' | 'leader' | 'user'; group_id: string; groups?: string[]
  disabled: boolean; must_change: boolean; created_at: string
  avatar_url?: string; avatar_color?: string; has_avatar?: boolean
}
type PermCheck = {
  name: string; path: string; host_path: string; writable: boolean; ok: boolean; hint: string
}
type PermReport = { ok: boolean; failed: number; items: PermCheck[]; fix: string }
const roleName = (role: string) => role === 'admin' ? '管理员' : role === 'leader' ? '组长' : '成员'
const ADMIN_PAGE_SIZE = 8

function AdminPager({ page, total, onChange }: { page: number; total: number; onChange: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / ADMIN_PAGE_SIZE))
  if (total <= ADMIN_PAGE_SIZE) return null
  const nums: number[] = []
  const start = Math.max(1, Math.min(page - 2, pages - 4))
  for (let i = start; i <= Math.min(pages, start + 4); i++) nums.push(i)
  return (
    <div className="mt-3 flex flex-wrap items-center justify-center gap-1.5">
      <button className="btn py-1 text-xs" disabled={page <= 1} onClick={() => onChange(page - 1)}>上一页</button>
      {nums.map(n => (
        <button key={n} onClick={() => onChange(n)}
          className={`btn min-w-8 px-2 py-1 text-xs ${n === page ? 'btn-primary' : ''}`}>{n}</button>
      ))}
      <button className="btn py-1 text-xs" disabled={page >= pages} onClick={() => onChange(page + 1)}>下一页</button>
      <span className="ml-1 text-[11px] text-slate-400">{page}/{pages}</span>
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
      <button type="button" onClick={() => setOpen(v => !v)} aria-expanded={open} aria-label="切换前台查看范围"
        className={`flex w-full items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left text-sm transition ${
          open ? 'border-blue-300 bg-blue-50 text-blue-700' : 'border-slate-200 bg-white text-slate-700 hover:border-slate-300 hover:bg-slate-50'
        }`}>
        <Icon name="users" className="h-4 w-4 shrink-0 opacity-70" />
        <span className="min-w-0 flex-1 truncate font-medium">{current?.name || '全部组'}</span>
        {saving
          ? <span className="fp-pulse h-1.5 w-1.5 shrink-0 rounded-full bg-blue-600" title="同步中" />
          : <svg viewBox="0 0 16 16" className={`h-3.5 w-3.5 shrink-0 opacity-50 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} fill="none" stroke="currentColor" strokeWidth="1.8"><path d="m4 6 4 4 4-4" /></svg>}
      </button>
      {open && (
        <div className="fp-pop absolute left-0 right-0 z-50 mt-2 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-[0_18px_48px_rgba(16,24,40,.14)]">
          <div className="px-2.5 pb-1.5 pt-2 text-[10px] font-semibold uppercase tracking-[.14em] text-slate-400">前台可见范围</div>
          <div className="max-h-[280px] overflow-y-auto">
            {options.map(g => {
              const active = (g.id || '') === value
              return (
                <button key={g.id || '__all__'} type="button" onClick={() => { setOpen(false); onChange(g.id) }}
                  className={`flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ${active ? 'bg-blue-50 text-blue-700' : 'text-slate-700 hover:bg-slate-50'}`}>
                  <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-[11px] font-semibold ${active ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-500'}`}>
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
    ? { ring: 'bg-rose-50 text-rose-600', bar: 'bg-rose-500' }
    : toast.kind === 'info'
      ? { ring: 'bg-slate-100 text-slate-600', bar: 'bg-slate-500' }
      : { ring: 'bg-emerald-50 text-emerald-600', bar: 'bg-emerald-500' }
  return (
    <div key={toast.id} className="fp-toast-in fixed right-4 top-4 z-[80] flex max-w-[min(360px,calc(100vw-2rem))] items-center gap-2.5 overflow-hidden rounded-2xl border border-slate-200 bg-white/95 py-2.5 pl-3 pr-2.5 shadow-[0_12px_36px_rgba(16,24,40,.14)] backdrop-blur-xl" role="status">
      <span className={`absolute left-0 top-0 h-full w-[3px] ${tone.bar}`} />
      <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full ${tone.ring}`}>
        <Icon name={toast.kind === 'success' ? 'check' : 'info'} className="h-3.5 w-3.5" />
      </span>
      <span className="min-w-0 flex-1 truncate text-xs font-medium text-slate-800">{toast.text}</span>
      <button className="rounded-lg p-1 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700" onClick={onClose} aria-label="关闭提示"><Icon name="close" className="h-3 w-3" /></button>
    </div>
  )
}

function AdminAvatar({ uid, name, color, size = 'sm' }: {
  uid?: string | null; name?: string; color?: string; size?: 'sm' | 'md'
}) {
  const [failed, setFailed] = useState(false)
  const box = size === 'md' ? 'h-10 w-10 rounded-2xl text-sm' : 'h-8 w-8 rounded-xl text-xs'
  const initial = (name || '').trim().slice(0, 1).toUpperCase()
  if (!uid || failed) {
    return <div className={`flex shrink-0 items-center justify-center font-semibold text-white ${box}`}
      style={{ background: color || '#6366f1' }}>
      {initial || <Icon name="user" className="h-3.5 w-3.5" />}
    </div>
  }
  return <img src={`/api/v1/avatar/${encodeURIComponent(uid)}`} alt={name || '头像'}
    onError={() => setFailed(true)} className={`shrink-0 object-cover ${box}`} />
}

type AccountState = { id: string; label: string; disabled: boolean }
type Device = { device: string; label: string; last_seen: string; arrived: number; total: number; disabled: boolean }
type AdminNote = {
  id: number; group_id: string; group_name?: string; from: string; from_id?: string | null
  to: string | null; text: string; created_at: string; read_by: string[]; hidden_by: string[]
}
type Settings = Record<string, string>
type PortInfo = {
  default_port: number; running_port: number; configured_port: number
  needs_restart: boolean; auto_restart: boolean; restarting: boolean
  managed: boolean; external_port: number | null; access_port: number
  port_file: string; host_path: string; reserved_ports: number[]
  restart_url: string; front_url: string
}

export default function App() {
  const [me, setMe] = useState<any>(null)
  const [tab, setTab] = useState<Tab>('overview')
  const [groups, setGroups] = useState<Group[]>([])
  const [users, setUsers] = useState<AdminUser[]>([])
  const [userSearch, setUserSearch] = useState('')
  const [userPage, setUserPage] = useState(1)
  const [settings, setSettings] = useState<Settings>({})
  const [accounts, setAccounts] = useState<AccountState[]>([])
  const [accountSearch, setAccountSearch] = useState('')
  const [accountPage, setAccountPage] = useState(1)
  const [devices, setDevices] = useState<Device[]>([])
  const [logs, setLogs] = useState<string[]>([])
  const [logMeta, setLogMeta] = useState('')
  const [adminNotes, setAdminNotes] = useState<AdminNote[]>([])
  const [noteSearch, setNoteSearch] = useState('')
  const [notePage, setNotePage] = useState(1)
  const [noteTotal, setNoteTotal] = useState(0)
  const [noteHiddenTotal, setNoteHiddenTotal] = useState(0)
  const [push, setPush] = useState<any>({})
  const [toast, setToast] = useState<ToastItem | null>(null)
  const [viewSaving, setViewSaving] = useState(false)
  const [loginId, setLoginId] = useState('admin')
  const [loginPw, setLoginPw] = useState('')
  const [loginMsg, setLoginMsg] = useState('')
  const [busy, setBusy] = useState(false)
  const [challenge, setChallenge] = useState<any>(null)
  const [captchaText, setCaptchaText] = useState('')
  const [slideToken, setSlideToken] = useState('')
  const [formHash, setFormHash] = useState(location.hash)
  const challengeLoadedRef = useRef(false)
  const toastTimer = useRef<number | null>(null)
  const toastSeq = useRef(0)
  const adminViewRef = useRef('')
  const switchingRef = useRef(false)
  const noteQueryRef = useRef('')
  const notePageRef = useRef(1)

  const [newGroupId, setNewGroupId] = useState('')
  const [newGroupName, setNewGroupName] = useState('')
  const [newUserId, setNewUserId] = useState('')
  const [newUserName, setNewUserName] = useState('')
  const [newUserPw, setNewUserPw] = useState('')
  const [newUserRole, setNewUserRole] = useState('user')
  const [newUserGroup, setNewUserGroup] = useState('')
  const [newAccountId, setNewAccountId] = useState('')
  const [newAccountLabel, setNewAccountLabel] = useState('')
  const [editUser, setEditUser] = useState<AdminUser | null>(null)
  const [smtp, setSmtp] = useState<Settings>({})
  const [smtpTestTo, setSmtpTestTo] = useState('')
  const [avatarDir, setAvatarDir] = useState('avatars')
  const [permReport, setPermReport] = useState<PermReport | null>(null)
  const [portInfo, setPortInfo] = useState<PortInfo | null>(null)
  const [portDraft, setPortDraft] = useState('8793')

  const notify = useCallback((msg: string, kind?: ToastKind, duration = 2600) => {
    const resolved: ToastKind = kind || (/失败|错误|不可用|超时|无效|无权/.test(msg) ? 'error'
      : /^请|^至少/.test(msg) ? 'info' : 'success')
    setToast({ id: ++toastSeq.current, text: msg, kind: resolved })
    if (toastTimer.current) window.clearTimeout(toastTimer.current)
    toastTimer.current = window.setTimeout(() => setToast(null), duration)
  }, [])

  useEffect(() => { setUserPage(1) }, [userSearch])
  useEffect(() => { setAccountPage(1) }, [accountSearch])

  const loadChallenge = useCallback(async () => {
    challengeLoadedRef.current = true
    setSlideToken('')
    setCaptchaText('')
    try { setChallenge(await api('/api/v1/login/challenge')) } catch { setChallenge(null) }
  }, [])

  const loadAdminNotes = useCallback(async (page = notePageRef.current) => {
    try {
      const query = new URLSearchParams({
        q: noteQueryRef.current, limit: String(ADMIN_PAGE_SIZE),
        offset: String((page - 1) * ADMIN_PAGE_SIZE),
      })
      const gid = adminViewRef.current
      if (gid) query.set('group_id', gid)
      const data = await api<any>(`/api/v1/admin/notes?${query.toString()}`)
      const total = Number(data.total || 0)
      const pages = Math.max(1, Math.ceil(total / ADMIN_PAGE_SIZE))
      const safePage = Math.min(Math.max(1, page), pages)
      if (safePage !== page) {
        notePageRef.current = safePage
        setNotePage(safePage)
        await loadAdminNotes(safePage)
        return
      }
      setAdminNotes(data.notes || [])
      setNoteTotal(total)
      setNoteHiddenTotal(Number(data.hidden_total || 0))
    } catch {
      setAdminNotes([]); setNoteTotal(0); setNoteHiddenTotal(0)
    }
  }, [])

  const searchAdminNotes = useCallback((value: string) => {
    noteQueryRef.current = value
    notePageRef.current = 1
    setNoteSearch(value)
    setNotePage(1)
    void loadAdminNotes(1)
  }, [loadAdminNotes])

  const goAdminNotePage = useCallback((page: number) => {
    notePageRef.current = page
    setNotePage(page)
    void loadAdminNotes(page)
  }, [loadAdminNotes])

  const loadPermChecks = useCallback(async () => {
    try {
      const j = await api<any>('/api/v1/admin/permission-check')
      setPermReport(j.permission || null)
    } catch { setPermReport(null) }
  }, [])

  const loadPortInfo = useCallback(async () => {
    try {
      const j = await api<any>('/api/v1/admin/server/port')
      const info: PortInfo | null = j.port || null
      setPortInfo(info)
      if (info) setPortDraft(String(info.configured_port))
    } catch { setPortInfo(null) }
  }, [])

  const load = useCallback(async () => {
    try {
      const m = await api<any>('/api/v1/me')
      if (!m.logged_in) {
        setMe({ logged_in: false })
        if (!challengeLoadedRef.current) void loadChallenge()
        return
      }
      setMe(m)
      if (m.user?.role !== 'admin') return

      const [g, u, a, d, p, pm, pi] = await Promise.allSettled([
        api<any>('/api/v1/admin/groups'),
        api<any>('/api/v1/admin/users'),
        api<any>('/api/v1/accounts/state'),
        api<any>('/api/v1/devices'),
        api<any>('/api/v1/push'),
        loadPermChecks(),
        loadPortInfo(),
      ])
      if (pm.status === 'rejected') setPermReport(null)
      if (pi.status === 'rejected') setPortInfo(null)
      if (g.status === 'fulfilled') {
        setGroups(g.value.groups || [])
        const fresh = { ...(g.value.settings || {}) }
        if (switchingRef.current) fresh.admin_view_groups = adminViewRef.current
        setSettings(fresh)
        setAvatarDir(fresh.avatar_dir || 'avatars')
      }
      if (u.status === 'fulfilled') setUsers(u.value.users || [])
      if (a.status === 'fulfilled') setAccounts(a.value.accounts || [])
      if (d.status === 'fulfilled') setDevices(d.value.devices || [])
      if (p.status === 'fulfilled') setPush(p.value)
      if (tab === 'logs') void loadLogs()
      if (tab === 'notes') void loadAdminNotes()
    } catch { /* api() 已处理 401 */ }
  }, [loadChallenge, loadAdminNotes, loadPermChecks, loadPortInfo, tab])

  async function loadLogs() {
    try {
      const j = await api<any>('/api/v1/logs?lines=400')
      setLogs(j.lines || [])
      setLogMeta(`dry_run=${j.dry_run} · target=${j.target} · ${j.file}`)
    } catch (e: any) { setLogs([`读取失败：${e.message}`]) }
  }

  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const onPermission = (e: Event) => {
      const d = (e as CustomEvent<{ message?: string; hint?: string }>).detail || {}
      notify(d.hint || d.message || '没有权限执行该操作', 'error', 6000)
    }
    const onHash = () => setFormHash(location.hash)
    window.addEventListener('fp:permission-denied', onPermission)
    window.addEventListener('hashchange', onHash)
    return () => {
      window.removeEventListener('fp:permission-denied', onPermission)
      window.removeEventListener('hashchange', onHash)
    }
  }, [notify])

  async function withBusy(fn: () => Promise<void>) {
    setBusy(true)
    try { await fn() } finally { setBusy(false) }
  }

  async function action(path: string, body?: any, success = '已保存'): Promise<boolean> {
    try { await post(path, body); notify(success); await load(); return true }
    catch (e: any) { notify(`操作失败：${e.message}`, 'error'); return false }
  }

  async function doLogin() {
    setLoginMsg('登录中…')
    try {
      await post('/api/v1/admin/login', {
        id: loginId.trim().toLowerCase(), password: loginPw,
        captcha_id: challenge?.captcha?.id, captcha_text: captchaText,
        slide_token: slideToken,
      })
      setLoginPw(''); setLoginMsg(''); await load()
    } catch (e: any) { setLoginMsg(e.message || '登录失败'); void loadChallenge() }
  }

  async function doLogout() {
    await post('/api/v1/logout').catch(() => {})
    setMe({ logged_in: false }); setUsers([]); setGroups([]); closeForm()
    void loadChallenge()
  }

  async function saveSetting(key: string, value: any): Promise<boolean> {
    const prev = settings[key]
    const stored = typeof value === 'boolean' ? (value ? '1' : '0') : String(value)
    setSettings(s => ({ ...s, [key]: stored }))
    try {
      await post('/api/v1/admin/settings', { [key]: value })
      notify('设置已生效')
      await load()
      return true
    } catch (e: any) {
      setSettings(s => ({ ...s, [key]: prev }))
      notify(`设置失败：${e.message}`, 'error')
      return false
    }
  }

  async function saveAvatarDir() {
    const value = avatarDir.trim() || 'avatars'
    await withBusy(async () => {
      try {
        const j: any = await post('/api/v1/admin/settings', { avatar_dir: value })
        setAvatarDir(j.settings?.avatar_dir || value)
        const moved = Number(j.avatar_files_moved || 0)
        notify(moved ? `头像路径已保存，已迁移 ${moved} 个文件` : '头像存储路径已保存')
        await load()
      } catch (e: any) { notify(`保存失败：${e.message}`, 'error') }
    })
  }

  async function savePort() {
    if (portInfo?.managed) {
      notify('单镜像 / 飞牛安装的端口请到应用中心「设置 → 访问端口」修改', 'info')
      return
    }
    const raw = portDraft.trim()
    if (!/^\d+$/.test(raw)) { notify('请输入 1024-65535 之间的端口数字', 'error'); return }
    const port = Number(raw)
    if (port < 1024 || port > 65535) { notify('端口必须在 1024-65535 之间', 'error'); return }
    await withBusy(async () => {
      try {
        const j: any = await post('/api/v1/admin/server/port', { port })
        const info: PortInfo | null = j.port || null
        setPortInfo(info)
        if (info) setPortDraft(String(info.configured_port))
        notify(j.message || '端口已保存', 'success', info?.restarting ? 9000 : 3600)
      } catch (e: any) {
        notify(`端口修改失败：${e.message}`, 'error', 6000)
      }
    })
  }

  async function chooseAdminView(next: string) {
    const prev = settings.admin_view_groups || ''
    if (next === prev || viewSaving) return
    const label = next ? (groups.find(g => g.id === next)?.name || next) : '全部组'
    adminViewRef.current = next
    switchingRef.current = true
    setViewSaving(true)
    setSettings(s => ({ ...s, admin_view_groups: next }))
    notePageRef.current = 1; setNotePage(1)
    if (tab === 'notes') void loadAdminNotes(1)
    try {
      await post('/api/v1/admin/settings', { admin_view_groups: next })
      notify(`已切换到「${label}」`)
      await load()
    } catch (e: any) {
      adminViewRef.current = prev
      setSettings(s => ({ ...s, admin_view_groups: prev }))
      notify(`切换失败，已回到「${prev ? (groups.find(g => g.id === prev)?.name || prev) : '全部组'}」`, 'error')
    } finally {
      switchingRef.current = false
      setViewSaving(false)
    }
  }

  async function setGroupInvite(g: Group, enabled: boolean): Promise<boolean> {
    setGroups(prev => prev.map(x => x.id === g.id ? { ...x, leader_can_invite: enabled } : x))
    const ok = await action('/api/v1/admin/group/invite', { id: g.id, enabled },
      enabled ? '已允许组长管理组员' : '已收回组长管理权限')
    if (!ok) setGroups(prev => prev.map(x => x.id === g.id ? { ...x, leader_can_invite: !!g.leader_can_invite } : x))
    return ok
  }

  async function toggleAccountState(a: AccountState, enabled: boolean): Promise<boolean> {
    setAccounts(prev => prev.map(x => x.id === a.id ? { ...x, disabled: !enabled } : x))
    const ok = await action('/api/v1/accounts/toggle', { id: a.id, enabled },
      enabled ? '账号已启用' : '账号已停用')
    if (!ok) setAccounts(prev => prev.map(x => x.id === a.id ? { ...x, disabled: a.disabled } : x))
    return ok
  }

  async function testSmtp(payload?: any) {
    const target = (payload?.target ?? smtpTestTo).trim()
    if (!target) { notify('请填写测试收件邮箱'); return }
    try {
      const j: any = await post('/api/v1/admin/notify/test', { ...(payload || {}), target })
      notify(j.message || '测试邮件已发送')
    } catch (e: any) { notify(`失败：${e.message}`) }
  }

  function openForm(kind: string, params?: Record<string, string>) {
    const query = params ? '?' + new URLSearchParams(params).toString() : ''
    location.hash = `#/form/${kind}${query}`
    setFormHash(location.hash)
    if (kind === 'smtp') {
      setSmtp({ smtp_host: settings.smtp_host || '', smtp_port: settings.smtp_port || '465',
        smtp_user: settings.smtp_user || '', smtp_from: settings.smtp_from || '',
        overdue_hours: settings.overdue_hours || '72', smtp_pass: '' })
    }
  }

  function closeForm() {
    history.pushState('', document.title, location.pathname + location.search)
    setFormHash('')
  }

  const formMatch = /^#\/form\/([a-z-]+)(?:\?(.*))?$/.exec(formHash)
  const formKind = formMatch?.[1]
  const formParams = new URLSearchParams(formMatch?.[2] || '')

  /* ------------------------------ 登录 ------------------------------ */
  if (!me?.logged_in) {
    return (
      <div className="flex min-h-dvh items-center justify-center px-4">
        <div className="w-full max-w-sm">
          <div className="mb-7 text-center">
            <div className="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-slate-900 text-white shadow-lg">
              <Icon name="settings" className="h-7 w-7" />
            </div>
            <h1 className="text-xl font-semibold text-slate-900">后台管理</h1>
            <p className="mt-1.5 text-sm text-slate-500">FamilyParcel 管理控制台</p>
          </div>
          <form className="card space-y-4 p-6" onSubmit={e => { e.preventDefault(); void withBusy(doLogin) }}>
            <div>
              <label className="label">管理员账号</label>
              <input className="input" value={loginId} onChange={e => setLoginId(e.target.value)} />
            </div>
            <div>
              <label className="label">密码</label>
              <input className="input" type="password" autoComplete="current-password" value={loginPw} onChange={e => setLoginPw(e.target.value)} />
            </div>
            <LoginVerification
              challenge={challenge}
              captchaText={captchaText}
              onCaptchaTextChange={setCaptchaText}
              onRefresh={() => loadChallenge()}
              onSlideToken={setSlideToken}
              onSlideFail={() => setSlideToken('')}
            />
            <button type="submit" className="btn btn-primary w-full py-2.5" disabled={busy}>登录后台</button>
            {loginMsg && <p className="text-center text-xs text-rose-600">{loginMsg}</p>}
          </form>
        </div>
      </div>
    )
  }

  if (me.user?.role !== 'admin') {
    return (
      <div className="flex min-h-dvh items-center justify-center px-4">
        <div className="card max-w-sm p-8 text-center">
          <p className="text-sm text-slate-600">当前账号没有管理员权限。</p>
          <a className="btn btn-primary mt-5 inline-flex" href={FRONTEND_URL}>返回前台</a>
        </div>
      </div>
    )
  }

  const userFiltered = users.filter(u => {
    const q = userSearch.trim().toLowerCase()
    if (!q) return true
    return [u.id, u.username, roleName(u.role), ...(u.groups || [u.group_id])]
      .some(v => String(v || '').toLowerCase().includes(q))
  })
  const accountFiltered = accounts.filter(a => {
    const q = accountSearch.trim().toLowerCase()
    if (!q) return true
    const username = users.find(u => u.id === a.id)?.username || ''
    return [a.id, a.label, username].some(v => String(v || '').toLowerCase().includes(q))
  })
  const userPageSafe = Math.min(userPage, Math.max(1, Math.ceil(userFiltered.length / ADMIN_PAGE_SIZE)))
  const accountPageSafe = Math.min(accountPage, Math.max(1, Math.ceil(accountFiltered.length / ADMIN_PAGE_SIZE)))
  const pagedUsers = userFiltered.slice((userPageSafe - 1) * ADMIN_PAGE_SIZE, userPageSafe * ADMIN_PAGE_SIZE)
  const pagedAccounts = accountFiltered.slice((accountPageSafe - 1) * ADMIN_PAGE_SIZE, accountPageSafe * ADMIN_PAGE_SIZE)

  const tabs: { id: Tab; label: string }[] = [
    { id: 'overview', label: '概览' },
    { id: 'groups', label: '分组' },
    { id: 'users', label: '成员' },
    { id: 'notes', label: '留言' },
    { id: 'accounts', label: '账号' },
    { id: 'logs', label: '日志' },
  ]

  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-30 border-b border-slate-200/80 bg-white/85 backdrop-blur-xl">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white"><Icon name="settings" className="h-5 w-5" /></div>
            <div>
              <h1 className="text-sm font-semibold text-slate-900 sm:text-base">后台管理</h1>
              <p className="text-[11px] text-slate-500">{me.user.username} · 管理员</p>
            </div>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <a className="top-btn" href={FRONTEND_URL}>返回前台</a>
            <button className="icon-btn" title="刷新" onClick={() => void load()}><Icon name="refresh" className="h-4 w-4" /></button>
            <button className="icon-btn" title="退出" onClick={() => void doLogout()}><Icon name="logout" className="h-4 w-4" /></button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 pb-20 pt-5 sm:px-6">
        <nav className="flex gap-1 overflow-x-auto rounded-2xl border border-slate-200/80 bg-white p-1">
          {tabs.map(t => (
            <button key={t.id} onClick={() => {
              setTab(t.id)
              if (t.id === 'logs') void loadLogs()
              if (t.id === 'notes') void loadAdminNotes(1)
            }}
              className={`whitespace-nowrap rounded-xl px-4 py-2 text-sm font-medium transition ${tab === t.id ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-50'}`}>
              {t.label}
            </button>
          ))}
        </nav>

        <div className="mt-5">
          {tab === 'overview' && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="card p-5">
                <h2 className="text-base font-semibold">全局设置</h2>
                <div className="mt-4 space-y-3">
                  <Toggle label="开放注册" checked={settings.allow_register === '1'}
                    onChange={v => void saveSetting('allow_register', v)} />
                  <Toggle label="允许成员自行改密码" checked={settings.allow_self_edit_password === '1'}
                    onChange={v => void saveSetting('allow_self_edit_password', v)} />
                  <Toggle label="允许成员自行改用户名" checked={settings.allow_self_edit_username === '1'}
                    onChange={v => void saveSetting('allow_self_edit_username', v)} />
                  <Toggle label="登录图形验证码" checked={settings.login_captcha === '1'}
                    onChange={v => void saveSetting('login_captcha', v)} />
                  <Toggle label="登录滑块验证" checked={settings.login_slide === '1'}
                    onChange={v => void saveSetting('login_slide', v)} />
                </div>
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">头像存储</h2>
                <p className="mt-1 text-xs leading-relaxed text-slate-500">
                  成员上传的头像保存在此目录。飞牛应用可直接填写 NAS 上的真实路径（如 /vol2/@appdata/familyparcel/avatars），系统会自动映射到容器内；也可填写 avatars 使用默认目录。
                </p>
                <div className="mt-4 flex gap-2">
                  <input className="input py-1.5 text-xs" value={avatarDir}
                    onChange={e => setAvatarDir(e.target.value)} placeholder="avatars" />
                  <button className="btn btn-primary shrink-0 py-1.5 text-xs" disabled={busy}
                    onClick={() => void saveAvatarDir()}>保存路径</button>
                </div>
                <p className="mt-2 text-[11px] text-slate-400">
                  当前：{settings.avatar_dir || 'avatars'} · 修改后会自动把已有头像复制到新目录。
                </p>
                <div className="mt-4 flex items-center gap-2 rounded-xl bg-slate-50 px-3 py-2 text-[11px] text-slate-500">
                  <AdminAvatar uid="admin" name="管理员" color="#6366f1" size="md" />
                  <span>未上传头像时按昵称首字生成；注册时随机分配底色。</span>
                </div>
              </div>
              <div className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-base font-semibold">服务端口</h2>
                    {portInfo?.managed ? (
                      <p className="mt-1 text-xs leading-relaxed text-slate-500">
                        单镜像 / 飞牛安装：外部访问端口由安装向导或 Docker 映射决定，容器内固定 {portInfo.default_port}。此处只读；
                        要改端口请到飞牛应用中心「设置 → 访问端口」，Docker 部署请重建容器时调整 -p 映射。
                      </p>
                    ) : (
                      <p className="mt-1 text-xs text-slate-500">
                        默认端口 {portInfo?.default_port ?? 8793}。修改后写入端口配置并重启容器，请用新地址访问。
                      </p>
                    )}
                  </div>
                  <span className={`badge ${portInfo?.managed
                    ? 'bg-indigo-50 text-indigo-700'
                    : portInfo?.needs_restart ? 'bg-amber-50 text-amber-700' : 'bg-emerald-50 text-emerald-700'}`}>
                    {portInfo?.managed ? '由安装向导管理' : portInfo?.needs_restart ? '待重启生效' : '运行中'}
                  </span>
                </div>
                {portInfo?.managed ? (
                  <>
                    <div className="mt-3 flex flex-wrap gap-2 text-[11px] text-slate-400">
                      <span className="badge bg-indigo-50 text-indigo-700">
                        外部访问 {portInfo.external_port ?? portInfo.access_port}
                      </span>
                      <span className="badge bg-slate-100 text-slate-600">容器内 {portInfo.running_port}</span>
                    </div>
                    <p className="mt-2 break-all font-mono text-[10px] text-slate-400">
                      端口配置：{portInfo.port_file || '—'} · 飞牛路径：{portInfo.host_path || '—'}
                    </p>
                    <button className="btn mt-2 py-1.5 text-xs" onClick={() => void loadPortInfo()}>
                      <Icon name="refresh" className="h-3.5 w-3.5" />刷新
                    </button>
                  </>
                ) : (
                  <>
                    <div className="mt-4 flex gap-2">
                      <input className="input py-1.5 text-xs" value={portDraft} inputMode="numeric"
                        onChange={e => setPortDraft(e.target.value)} placeholder="8793" />
                      <button className="btn btn-primary shrink-0 py-1.5 text-xs" disabled={busy || !portInfo}
                        onClick={() => void savePort()}>保存并重启</button>
                      <button className="btn shrink-0 py-1.5 text-xs" onClick={() => void loadPortInfo()}>
                        <Icon name="refresh" className="h-3.5 w-3.5" />刷新
                      </button>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-slate-400">
                      <span className="badge bg-slate-100 text-slate-600">当前运行 {portInfo?.running_port ?? '—'}</span>
                      <span className="badge bg-slate-100 text-slate-600">已保存 {portInfo?.configured_port ?? '—'}</span>
                      <span className="badge bg-slate-100 text-slate-600">默认 {portInfo?.default_port ?? 8793}</span>
                    </div>
                    <p className="mt-2 break-all font-mono text-[10px] text-slate-400">
                      配置文件：{portInfo?.port_file || '—'} · 飞牛：{portInfo?.host_path || '—'}
                    </p>
                    {portInfo?.restarting && (
                      <div className="mt-3 rounded-xl bg-indigo-50 px-3 py-2 text-[11px] leading-relaxed text-indigo-700">
                        服务正在重启，后台新地址：<a className="underline" href={portInfo.restart_url}>{portInfo.restart_url}</a>
                      </div>
                    )}
                    {portInfo && !portInfo.auto_restart && portInfo.needs_restart && (
                      <div className="mt-3 rounded-xl bg-amber-50 px-3 py-2 text-[11px] leading-relaxed text-amber-700">
                        当前部署未开启自动重启，请重启 FamilyParcel 服务后生效。
                      </div>
                    )}
                    {!!portInfo?.reserved_ports.length && (
                      <p className="mt-2 text-[10px] text-slate-400">保留端口：{portInfo.reserved_ports.join('、')}（采集器使用）</p>
                    )}
                  </>
                )}
              </div>
              <div className="card p-5 lg:col-span-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-base font-semibold">权限自检</h2>
                    <p className="mt-1 text-xs text-slate-500">部署后或改过飞牛目录权限后点「重新检查」，异常项会直接给出修复步骤。</p>
                  </div>
                  <button className="btn py-1.5 text-xs" onClick={() => void loadPermChecks()}>
                    <Icon name="refresh" className="h-3.5 w-3.5" />重新检查
                  </button>
                </div>
                {!permReport ? (
                  <p className="mt-3 text-xs text-slate-400">尚未获取检查结果。</p>
                ) : (
                  <div className="mt-3 space-y-2">
                    <div className={`rounded-xl px-3 py-2 text-xs ${permReport.failed
                      ? 'bg-rose-50 text-rose-700' : 'bg-emerald-50 text-emerald-700'}`}>
                      {permReport.failed
                        ? `${permReport.failed} 项权限异常，请按下方提示修复后重启 familyparcel-hub 容器`
                        : '全部关键目录权限正常'}
                    </div>
                    {permReport.items.map(item => (
                      <div key={item.path} className="rounded-xl border border-slate-200 px-3 py-2">
                        <div className="flex flex-wrap items-center gap-2 text-xs">
                          <span className={`h-1.5 w-1.5 rounded-full ${item.ok ? 'bg-emerald-500' : 'bg-rose-500'}`} />
                          <span className="font-medium text-slate-700">{item.name}</span>
                          <span className={`badge ${item.ok ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'}`}>
                            {item.ok ? '正常' : '异常'}
                          </span>
                          <span className="ml-auto font-mono text-[11px] text-slate-400">{item.host_path}</span>
                        </div>
                        {!item.ok && <p className="mt-1 text-[11px] leading-relaxed text-rose-600">{item.hint}</p>}
                      </div>
                    ))}
                  </div>
                )}
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">前台查看范围</h2>
                <p className="mt-1 text-xs text-slate-500">切换后立即同步到前台，取件看板与平台账号一起联动。</p>
                <div className="mt-4">
                  <GroupSwitcher groups={groups} value={settings.admin_view_groups || ''} saving={viewSaving} onChange={id => void chooseAdminView(id)} />
                </div>
                <div className="mt-5 border-t border-slate-100 pt-4">
                  <div className="text-xs text-slate-500">推送目标</div>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {['me', 'group'].map(t => (
                      <button key={t} className={`btn py-1.5 text-xs ${push.target === t ? 'btn-primary' : ''}`}
                        onClick={() => void action('/api/v1/push_target', { target: t }, '推送目标已切换')}>
                        {t === 'me' ? '私聊' : '群聊'}
                      </button>
                    ))}
                    <button className="btn py-1.5 text-xs" onClick={() => void action('/api/v1/test_push', undefined, '测试消息已发送')}>测试推送</button>
                  </div>
                  <p className="mt-2 text-[11px] text-slate-400">dry_run={String(push.dry_run)} · 真实推送需关闭 dry_run</p>
                </div>
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">成员提醒渠道</h2>
                <p className="mt-1 text-xs text-slate-500">成员在前台自行勾选 Bark / 邮箱 / Webhook；这里配置邮件发送服务与超时阈值。</p>
                <div className="mt-4 flex flex-wrap gap-2">
                  <span className="badge bg-slate-100 text-slate-600">超时阈值 {settings.overdue_hours || '72'} 小时</span>
                  <span className="badge bg-slate-100 text-slate-600">SMTP {settings.smtp_configured === '1' ? '已配置' : '未配置'}</span>
                </div>
                <div className="mt-4">
                  <input className="input py-1.5 text-xs" value={smtpTestTo}
                    onChange={e => setSmtpTestTo(e.target.value)} placeholder="测试收件邮箱" />
                  <button className="btn mt-2 w-full py-1.5 text-xs" disabled={!smtpTestTo.trim()}
                    onClick={() => void testSmtp()}>测试当前 SMTP 配置</button>
                  <p className="mt-1.5 text-[10px] text-slate-400">使用已保存的 SMTP 配置发送一封测试邮件。</p>
                </div>
                <button className="btn mt-3 w-full" onClick={() => openForm('smtp')}>填写邮件与超时设置</button>
              </div>
              <div className="card p-5 lg:col-span-2">
                <h2 className="text-base font-semibold">数据概览</h2>
                <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <Stat label="分组数" value={groups.length} />
                  <Stat label="成员数" value={users.length} />
                  <Stat label="账号数" value={accounts.length} />
                  <Stat label="设备数" value={devices.length} />
                </div>
              </div>
            </div>
          )}

          {tab === 'groups' && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="card p-5">
                <h2 className="text-base font-semibold">已有分组</h2>
                <div className="mt-4 space-y-2">
                  {groups.map(g => (
                    <div key={g.id} className="rounded-xl border border-slate-200 p-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div><div className="text-sm font-medium">{g.name}</div>
                          <div className="text-[11px] text-slate-400">id: {g.id} · {g.member_count ?? 0} 名成员</div></div>
                        <div className="flex gap-2">
                          <button className="btn py-1 text-xs" onClick={() => {
                            const name = window.prompt('新组名：', g.name)
                            if (name) void action('/api/v1/admin/group/rename', { id: g.id, name })
                          }}>改名</button>
                          <button className="btn btn-danger py-1 text-xs" onClick={() => {
                            if (window.confirm(`删除组 ${g.id}？成员与数据会移到其余分组。`))
                              void action('/api/v1/admin/group/remove', { id: g.id }, '组已删除')
                          }}>删除</button>
                        </div>
                      </div>
                      <div className="mt-3 grid gap-2 border-t border-slate-100 pt-3 sm:grid-cols-2">
                        <div className="flex min-h-[58px] flex-col justify-center rounded-xl border border-slate-200 px-3 py-2 transition-colors hover:border-slate-300 hover:bg-slate-50/60">
                          <span className="text-[11px] text-slate-500">本组组长（主账号）</span>
                          <select className="mt-1 w-full max-w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-800 outline-none transition focus:border-blue-500 focus:ring-4 focus:ring-blue-500/10"
                            value={g.leader_id || ''}
                            onChange={e => void action('/api/v1/admin/group/leader',
                              { id: g.id, leader_id: e.target.value },
                              e.target.value ? '已设置组长' : '已撤销组长')}>
                            <option value="">未设置</option>
                            {users.filter(u => u.groups?.includes(g.id) || u.group_id === g.id)
                              .filter(u => u.role !== 'admin')
                              .map(u => <option key={u.id} value={u.id}>{u.username}（{u.id}）</option>)}
                          </select>
                        </div>
                        <div className="flex min-h-[58px] items-center justify-between gap-2 rounded-xl border border-slate-200 px-3 py-2 transition-colors hover:border-slate-300 hover:bg-slate-50/60">
                          <span>
                            <span className="block text-xs text-slate-700">组长可管理组员</span>
                            <span className="block text-[10px] text-slate-400">仅限本组增删成员</span>
                          </span>
                          <Switch label="组长可管理组员" checked={!!g.leader_can_invite}
                            onChange={v => setGroupInvite(g, v)} />
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">新增分组</h2>
                <p className="mt-1 text-xs text-slate-500">独立表单页填写组 id 与名称。</p>
                <button className="btn btn-primary mt-5 w-full" onClick={() => {
                  setNewGroupId(''); setNewGroupName(''); openForm('group')
                }}>填写新增分组表单</button>
              </div>
            </div>
          )}

          {tab === 'users' && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-base font-semibold">成员列表</h2>
                  <input className="input max-w-[220px] py-1.5 text-xs" value={userSearch}
                    onChange={e => setUserSearch(e.target.value)} placeholder="搜索用户名 / 账号 id" />
                </div>
                <div className="mt-4 space-y-2">
                  {pagedUsers.map(u => (
                    <div key={u.id} className="rounded-xl border border-slate-200 p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <AdminAvatar uid={u.id} name={u.username} color={u.avatar_color} size="md" />
                          <div className="min-w-0">
                            <div className="text-sm font-medium">{u.username} <span className="ml-1 text-[11px] font-normal text-slate-400">{u.id}</span></div>
                            <div className="mt-0.5 text-[11px] text-slate-500">
                              {roleName(u.role)} · {(u.groups?.length ? u.groups : (u.group_id ? [u.group_id] : [])).map(id => groups.find(g => g.id === id)?.name || id).join(' / ') || '暂不分组'}
                              {u.disabled ? ' · 停用' : ''}
                            </div>
                          </div>
                        </div>
                        <div className="flex flex-wrap gap-2">
                          <button className="btn py-1 text-xs" onClick={() => { setEditUser(u); openForm('user-edit', { id: u.id }) }}>编辑</button>
                          <button className="btn py-1 text-xs" onClick={() => {
                            const pw = window.prompt(`给 ${u.id} 设置新密码（至少 6 位）：`)
                            if (!pw) return
                            const must = window.confirm('要求下次登录必须改密码？')
                            void action('/api/v1/admin/user/password', { id: u.id, password: pw, must_change: must }, '密码已重置')
                          }}>改密码</button>
                          {u.has_avatar && (
                            <button className="btn py-1 text-xs" onClick={() => {
                              if (window.confirm(`恢复 ${u.id} 的默认头像？`))
                                void action('/api/v1/admin/user/avatar/reset', { id: u.id }, '头像已重置')
                            }}>重置头像</button>
                          )}
                          {u.id !== 'admin' && (
                            <button className="btn btn-danger py-1 text-xs" onClick={() => {
                              if (window.confirm(`删除账号 ${u.id}？取件记录会保留。`))
                                void action('/api/v1/admin/user/remove', { id: u.id }, '账号已删除')
                            }}>删除</button>
                          )}
                        </div>
                      </div>
                    </div>
                  ))}
                  {userFiltered.length === 0 && <p className="text-xs text-slate-500">没有匹配的成员。</p>}
                </div>
                <AdminPager page={userPageSafe} total={userFiltered.length} onChange={setUserPage} />
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">新增成员</h2>
                <p className="mt-1 text-xs text-slate-500">独立表单页填写账号、角色；家庭组可稍后由你分配，留空则不属于任何组。</p>
                <button className="btn btn-primary mt-5 w-full" onClick={() => {
                  setNewUserId(''); setNewUserName(''); setNewUserPw(''); setNewUserGroup(''); openForm('user')
                }}>填写新增成员表单</button>
              </div>
            </div>
          )}

          {tab === 'notes' && (
            <div className="card p-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-base font-semibold">留言记录</h2>
                  <p className="mt-1 text-xs text-slate-500">
                    共 {noteTotal} 条{noteHiddenTotal > 0 && ` · ${noteHiddenTotal} 条已被成员清除显示`}。清除只影响成员前台，原始记录始终保留在数据库中。
                  </p>
                </div>
                <span className="badge bg-slate-100 text-slate-500">后台可查</span>
              </div>
              <div className="mt-4 flex flex-wrap gap-2">
                <input className="input min-w-[240px] flex-1 py-1.5 text-xs" value={noteSearch}
                  onChange={e => searchAdminNotes(e.target.value)}
                  placeholder="搜索留言内容 / 发送人 / 接收人 / 分组" />
                <GroupSwitcher groups={groups} value={settings.admin_view_groups || ''}
                  saving={viewSaving} onChange={id => void chooseAdminView(id)} />
              </div>
              <div className="mt-4 space-y-2">
                {adminNotes.map(n => (
                  <div key={n.id} className="rounded-xl border border-slate-200 p-3">
                    <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                      <AdminAvatar uid={n.from_id} name={n.from} />
                      <span className="font-medium text-slate-700">{n.from}</span>
                      <span>→</span><span>{n.to || '全体成员'}</span>
                      <span className="badge bg-slate-100 text-slate-500">{n.group_name || n.group_id}</span>
                      <span className="ml-auto">{fmtTime(n.created_at)}</span>
                    </div>
                    <p className="mt-2 text-sm text-slate-700">{n.text}</p>
                    <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                      <span>已读：{n.read_by.length ? n.read_by.join('、') : '无'}</span>
                      {n.hidden_by.length > 0 && (
                        <span className="rounded-md bg-amber-50 px-1.5 py-0.5 text-amber-700">
                          已清除显示：{n.hidden_by.join('、')}
                        </span>
                      )}
                    </div>
                  </div>
                ))}
                {adminNotes.length === 0 && <p className="text-xs text-slate-500">没有匹配的留言。</p>}
              </div>
              <AdminPager page={notePage} total={noteTotal} onChange={goAdminNotePage} />
            </div>
          )}

          {tab === 'accounts' && (
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="card p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-base font-semibold">抓取器账号</h2>
                  <input className="input max-w-[220px] py-1.5 text-xs" value={accountSearch}
                    onChange={e => setAccountSearch(e.target.value)} placeholder="搜索用户名 / 账号名 / id" />
                </div>
                <div className="mt-4 space-y-2">
                  {pagedAccounts.map(a => (
                    <div key={a.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3">
                      <div>
                        <div className="text-sm font-medium">{a.label}</div>
                        <div className="text-[11px] text-slate-400">
                          用户名：{users.find(u => u.id === a.id)?.username || '—'} · 账号名：{a.label} · 账号 id：{a.id}
                        </div>
                      </div>
                      <div className="flex gap-2">
                        <button className="btn py-1 text-xs" onClick={() => {
                          const label = window.prompt('显示名：', a.label)
                          if (label) void action('/api/v1/accounts/update', { id: a.id, label })
                        }}>改名</button>
                        <div className="flex items-center gap-2 rounded-xl border border-slate-200 px-2.5 py-1">
                          <span className="text-[11px] text-slate-500">{a.disabled ? '已停用' : '已启用'}</span>
                          <Switch label={a.disabled ? '启用抓取器账号' : '停用抓取器账号'} checked={!a.disabled}
                            disabled={!a.disabled && accounts.filter(x => !x.disabled).length <= 1}
                            title={!a.disabled && accounts.filter(x => !x.disabled).length <= 1 ? '至少要保留一个在用账号' : undefined}
                            onChange={v => toggleAccountState(a, v)} />
                        </div>
                        <button className="btn btn-danger py-1 text-xs" onClick={() => {
                          if (window.confirm(`删除账号 ${a.id}？`)) void action('/api/v1/accounts/remove', { id: a.id }, '账号已删除')
                        }}>删除</button>
                      </div>
                    </div>
                  ))}
                  {accountFiltered.length === 0 && <p className="text-xs text-slate-500">没有匹配的账号。</p>}
                </div>
                <AdminPager page={accountPageSafe} total={accountFiltered.length} onChange={setAccountPage} />
                <div className="mt-5 border-t border-slate-100 pt-4">
                  <button className="btn btn-primary w-full" onClick={() => {
                    setNewAccountId(''); setNewAccountLabel(''); openForm('account')
                  }}>填写新增抓取器账号表单</button>
                </div>
              </div>
              <div className="card p-5">
                <h2 className="text-base font-semibold">设备上报</h2>
                <div className="mt-4 space-y-2">
                  {devices.map(d => (
                    <div key={d.device} className="rounded-xl border border-slate-200 p-3 text-sm">
                      <div className="flex justify-between"><span className="font-medium">{d.label}</span><span className="text-xs text-slate-400">{d.disabled ? '停用' : '在用'}</span></div>
                      <div className="mt-1 text-[11px] text-slate-500">待取 {d.arrived} · 总计 {d.total} · 最近 {fmtTime(d.last_seen)}</div>
                    </div>
                  ))}
                  {devices.length === 0 && <p className="text-sm text-slate-500">暂无设备上报。</p>}
                </div>
              </div>
            </div>
          )}

          {tab === 'logs' && (
            <div className="card p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div><h2 className="text-base font-semibold">运行日志</h2><p className="mt-1 text-[11px] text-slate-400">{logMeta}</p></div>
                <button className="btn py-1.5 text-xs" onClick={() => void loadLogs()}><Icon name="refresh" className="h-3.5 w-3.5" />刷新</button>
              </div>
              <pre className="mt-4 max-h-[65vh] overflow-auto rounded-xl bg-slate-950 p-4 text-[11px] leading-relaxed text-slate-300">{logs.join('\n') || '（还没有日志）'}</pre>
            </div>
          )}
        </div>
      </main>

      {formKind && (
        <div className="fixed inset-0 z-50 overflow-y-auto bg-slate-50">
          <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur-xl">
            <div className="mx-auto flex max-w-xl items-center gap-3 px-4 py-3">
              <button className="icon-btn" onClick={closeForm}><Icon name="arrow" className="h-4 w-4 rotate-180" /></button>
              <h2 className="text-sm font-semibold text-slate-900">
                {({ group: '新增分组', user: '新增成员', 'user-edit': '编辑成员', account: '新增抓取器账号', smtp: '邮件与超时设置' } as Record<string, string>)[formKind] || '表单'}
              </h2>
            </div>
          </header>
          <main className="mx-auto max-w-xl px-4 py-6 sm:py-10">
            <form className="card space-y-5 p-5 sm:p-7" onSubmit={e => e.preventDefault()}>
              {formKind === 'group' && (
                <>
                  <Field label="组 id"><input className="input" value={newGroupId} onChange={e => setNewGroupId(e.target.value)} placeholder="如 g1" /></Field>
                  <Field label="组名"><input className="input" value={newGroupName} onChange={e => setNewGroupName(e.target.value)} placeholder="如 一组" /></Field>
                  <button className="btn btn-primary w-full" onClick={() => void withBusy(async () => {
                    await action('/api/v1/admin/group/add', { id: newGroupId.trim().toLowerCase(), name: newGroupName.trim() }, '组已创建')
                    setNewGroupId(''); setNewGroupName(''); closeForm()
                  })}>创建分组</button>
                </>
              )}
              {formKind === 'user' && (
                <>
                  <Field label="账号 id"><input className="input" value={newUserId} onChange={e => setNewUserId(e.target.value)} placeholder="如 papa" /></Field>
                  <Field label="用户名"><input className="input" value={newUserName} onChange={e => setNewUserName(e.target.value)} placeholder="如 爸爸" /></Field>
                  <Field label="初始密码"><input className="input" type="password" autoComplete="new-password" value={newUserPw} onChange={e => setNewUserPw(e.target.value)} placeholder="至少 6 位" /></Field>
                  <div className="grid grid-cols-2 gap-3">
                    <Field label="角色"><select className="input" value={newUserRole} onChange={e => setNewUserRole(e.target.value)}>
                      <option value="user">成员</option><option value="leader">组长</option><option value="admin">管理员</option>
                    </select></Field>
                    <Field label="所在组" hint="留空则不属于任何家庭组，仅本人可见自己的取件码。">
                      <select className="input" value={newUserGroup} onChange={e => setNewUserGroup(e.target.value)}>
                        <option value="">暂不分组</option>
                        {groups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                      </select>
                    </Field>
                  </div>
                  <button className="btn btn-primary w-full" onClick={() => void withBusy(async () => {
                    await action('/api/v1/admin/user/add', {
                      id: newUserId.trim().toLowerCase(), username: newUserName.trim(),
                      password: newUserPw, role: newUserRole, group_id: newUserGroup,
                    }, '成员已创建')
                    setNewUserId(''); setNewUserName(''); setNewUserPw(''); closeForm()
                  })}>创建成员</button>
                </>
              )}
              {formKind === 'user-edit' && editUser && (
                <>
                  <Field label="用户名"><input className="input" value={editUser.username} onChange={e => setEditUser({ ...editUser, username: e.target.value })} /></Field>
                  <Field label="角色"><select className="input" value={editUser.role} onChange={e => setEditUser({ ...editUser, role: e.target.value as any })}>
                    <option value="user">成员</option><option value="leader">组长</option><option value="admin">管理员</option>
                  </select></Field>
                  <Field label="主组" hint="选择「暂不分组」后该成员不再属于任何家庭组。">
                    <select className="input" value={editUser.group_id || ''} onChange={e => setEditUser({ ...editUser, group_id: e.target.value })}>
                      <option value="">暂不分组</option>
                      {groups.map(g => <option key={g.id} value={g.id}>{g.name}</option>)}
                    </select>
                  </Field>
                  <div className="flex items-center justify-between rounded-xl border border-slate-200 p-3 text-sm transition-colors hover:border-slate-300 hover:bg-slate-50/60">
                    停用账号
                    <Switch label="停用账号" checked={!!editUser.disabled}
                      onChange={v => setEditUser({ ...editUser, disabled: v })} />
                  </div>
                  <button className="btn btn-primary w-full" onClick={() => void action('/api/v1/admin/user/update', {
                    id: editUser.id, username: editUser.username, role: editUser.role,
                    group_id: editUser.group_id, disabled: editUser.disabled,
                  }, '成员已保存').then(closeForm)}>保存成员</button>
                </>
              )}
              {formKind === 'account' && (
                <>
                  <Field label="账号 id"><input className="input" value={newAccountId} onChange={e => setNewAccountId(e.target.value)} placeholder="2-16 位小写字母 / 数字 / 下划线" /></Field>
                  <Field label="显示名"><input className="input" value={newAccountLabel} onChange={e => setNewAccountLabel(e.target.value)} placeholder="如 爸爸" /></Field>
                  <button className="btn btn-primary w-full" onClick={() => void withBusy(async () => {
                    await action('/api/v1/accounts/add', { id: newAccountId.trim().toLowerCase(), label: newAccountLabel.trim() }, '账号已添加')
                    setNewAccountId(''); setNewAccountLabel(''); closeForm()
                  })}>添加抓取器账号</button>
                </>
              )}
              {formKind === 'smtp' && (
                <>
                  <Field label="超时阈值（小时）"><input className="input" type="number" min={1} value={smtp.overdue_hours} onChange={e => setSmtp({ ...smtp, overdue_hours: e.target.value })} /></Field>
                  <Field label="SMTP 主机"><input className="input" value={smtp.smtp_host} onChange={e => setSmtp({ ...smtp, smtp_host: e.target.value })} placeholder="smtp.example.com" /></Field>
                  <Field label="SMTP 端口"><input className="input" value={smtp.smtp_port} onChange={e => setSmtp({ ...smtp, smtp_port: e.target.value })} placeholder="465" /></Field>
                  <Field label="SMTP 账号"><input className="input" value={smtp.smtp_user} onChange={e => setSmtp({ ...smtp, smtp_user: e.target.value })} /></Field>
                  <Field label="SMTP 密码"><input className="input" type="password" autoComplete="new-password" value={smtp.smtp_pass} onChange={e => setSmtp({ ...smtp, smtp_pass: e.target.value })} placeholder="不修改可留空" /></Field>
                  <Field label="发件地址"><input className="input" value={smtp.smtp_from} onChange={e => setSmtp({ ...smtp, smtp_from: e.target.value })} placeholder="noreply@example.com" /></Field>
                  <Field label="测试收件邮箱" hint="可先测试当前填写的配置，确认收到后再保存。">
                    <input className="input" value={smtpTestTo} onChange={e => setSmtpTestTo(e.target.value)} placeholder="name@example.com" />
                  </Field>
                  <button type="button" className="btn w-full" onClick={() => void testSmtp(smtp)}>用当前表单配置发送测试邮件</button>
                  <button type="submit" className="btn btn-primary w-full" onClick={() => void action('/api/v1/admin/settings', smtp, '提醒设置已保存').then(closeForm)}>保存设置</button>
                </>
              )}
            </form>
          </main>
        </div>
      )}

      <Toast toast={toast} onClose={() => setToast(null)} />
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

function Switch({ label, checked, onChange, disabled = false, title }: {
  label: string; checked: boolean; onChange: (v: boolean) => boolean | void | Promise<boolean | void>; disabled?: boolean; title?: string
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
      title={title}
      disabled={disabled}
      onClick={() => void handle()}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors duration-200 focus:outline-none focus-visible:ring-4 focus-visible:ring-blue-500/15 ${
        local ? 'border-blue-600 bg-blue-600 shadow-sm' : 'border-slate-300 bg-slate-200'
      } ${disabled ? 'cursor-not-allowed opacity-50' : ''} ${pending ? 'opacity-70' : ''}`}
    >
      <span
        className={`inline-block h-[18px] w-[18px] transform rounded-full bg-white shadow-sm transition-transform duration-200 ${
          local ? 'translate-x-[22px]' : 'translate-x-[3px]'
        }`}
      />
    </button>
  )
}

function Toggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="flex items-center justify-between rounded-xl border border-slate-200 px-3.5 py-2.5 transition-colors hover:border-slate-300 hover:bg-slate-50/60">
      <span className="text-sm text-slate-700">{label}</span>
      <Switch label={label} checked={checked} onChange={onChange} />
    </div>
  )
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-xl bg-slate-50 p-3">
      <div className="text-xl font-semibold tabular-nums text-slate-900">{value}</div>
      <div className="mt-1 text-xs text-slate-500">{label}</div>
    </div>
  )
}
