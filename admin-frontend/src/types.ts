export type User = {
  id: string
  username: string
  role: 'admin' | 'leader' | 'user'
  group_id: string
  must_change: boolean
}

export type Me = {
  logged_in: boolean
  register_enabled?: boolean
  user?: User
  settings?: Record<string, string>
  groups?: { id: string; name: string }[]
  visible_groups?: string[]
}

export type Parcel = {
  hub_key: string
  owner: string
  platform: string
  pickup_code: string | null
  station: string | null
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
}

export type BindAccount = {
  account: string
  label: string
  platform: string
  bound: boolean
  valid: boolean | null
  bound_at: string | null
}

export type Version = { version: string; changelog: { version: string; date: string; note: string }[] }
