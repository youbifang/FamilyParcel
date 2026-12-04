export type User = {
  id: string
  username: string
  role: 'admin' | 'leader' | 'user'
  group_id: string
  must_change: boolean
  avatar_url?: string
  avatar_color?: string
  has_avatar?: boolean
}

export type UserGroup = {
  id: string
  name: string
  leader_id?: string
  share_enabled: number | boolean
  joined_at?: string
  member_count?: number
}

export type Me = {
  logged_in: boolean
  register_enabled?: boolean
  user?: User
  settings?: Record<string, string>
  groups?: { id: string; name: string; leader_id?: string; leader_can_invite?: boolean; member_count?: number }[]
  visible_groups?: string[]
  can_manage_members?: boolean
  user_groups?: UserGroup[]
  notify_prefs?: NotifyPrefs
}

export type NotifyPrefs = {
  bark: { enabled: boolean; target: string }
  email: { enabled: boolean; target: string }
  telegram: { enabled: boolean; target: string }
  wecom: { enabled: boolean; target: string }
  dingtalk: { enabled: boolean; target: string }
  webhook: { enabled: boolean; target: string }
  overdue_only: boolean
}

export type Invite = {
  code: string
  kind: 'group' | 'personal'
  group_id: string
  expires_at: number
  seconds_left: number
}

export type JoinRequest = {
  id: number
  kind: 'apply' | 'invite'
  group_id: string
  group_name: string
  applicant_id: string
  applicant_name: string
  sponsor_id: string
  sponsor_name: string
  text: string
  created_at: string
  status: string
  direction?: 'in' | 'out'
}

export type JoinRequests = { incoming: JoinRequest[]; outgoing: JoinRequest[] }

export type Note = {
  id: number
  group_id: string
  group_name?: string
  from: string
  from_id?: string | null
  to: string | null
  to_id?: string | null
  text: string
  created_at: string
  mine: boolean
  read: boolean
}

export type GroupMember = {
  id: string
  username: string
  role: 'admin' | 'leader' | 'user'
  share_enabled: boolean
  disabled: boolean
}

export type Member = {
  id: string
  username: string
  role: 'admin' | 'leader' | 'user'
  disabled: boolean
}

export type Parcel = {
  hub_key: string
  owner: string
  platform: string
  pickup_code: string | null
  /** 人工补填的取件码，仅在采集器没扫到真实码时兜底显示 */
  pickup_code_manual?: string | null
  pickup_code_source?: 'scanned' | 'manual' | ''
  station: string | null
  location?: string | null
  goods: string | null
  courier: string | null
  tracking: string | null
  status: string
  group_id: string | null
  arrived_at: string | null
  picked_at: string | null
  first_seen: string
  updated_at: string
  pick_override: string | null
  owner_id?: string | null
  hidden?: boolean
  age_hours?: number | null
  freshness?: 'new' | 'aging' | 'overdue' | ''
}

export type BindAccount = {
  account: string
  label: string
  username?: string
  group_ids?: string[]
  group_names?: string[]
  platform: string
  bound: boolean
  valid: boolean | null
  bound_at: string | null
  note?: string
  checked_at?: string
  cookie_count?: number
  cookie_names?: string[]
  cookie_preview?: string
  key_cookies?: string
  /** 平台账号自身的昵称 / 账号名（淘宝 tracknick、京东 pin、拼多多用户 ID） */
  nickname?: string
  /** 平台账号绑定的手机号，通常为脱敏格式（如 130****9981） */
  phone?: string
}

export type Version = { version: string; changelog: { version: string; date: string; note: string }[] }
