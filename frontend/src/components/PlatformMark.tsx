/** 自绘平台标识：几何轮廓 + 单字母，不引用第三方 logo。 */
export default function PlatformMark({ platform, size = 36 }: {
  platform?: string | null
  size?: number
}) {
  const key = (platform || '').toLowerCase()
  const styles: Record<string, { from: string; to: string; label: string; shape: 'bag' | 'circle' | 'box' }> = {
    taobao: { from: '#ff8a3d', to: '#f43f5e', label: '淘', shape: 'bag' },
    pdd: { from: '#fb7185', to: '#e11d48', label: '拼', shape: 'circle' },
    jd: { from: '#f43f5e', to: '#be123c', label: '京', shape: 'box' },
    // 暂不启用：快手 / 抖音 / 得物
    // kuaishou: { from: '#fb923c', to: '#f97316', label: '快', shape: 'circle' },
    // douyin: { from: '#334155', to: '#0f172a', label: '抖', shape: 'bag' },
    // dewu: { from: '#22d3ee', to: '#0891b2', label: '得', shape: 'box' },
    other: { from: '#64748b', to: '#334155', label: '其', shape: 'box' },
  }
  const s = styles[key] || { from: '#94a3b8', to: '#64748b', label: '其', shape: 'box' as const }
  const id = `pg-${key || 'other'}`
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" aria-label={s.label} role="img">
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor={s.from} />
          <stop offset="100%" stopColor={s.to} />
        </linearGradient>
      </defs>
      {s.shape === 'circle' ? (
        <circle cx="20" cy="20" r="17" fill={`url(#${id})`} />
      ) : s.shape === 'bag' ? (
        <path d="M8 13a3 3 0 0 1 3-3h18a3 3 0 0 1 3 3l-2 19a3 3 0 0 1-3 3H13a3 3 0 0 1-3-3z"
          fill={`url(#${id})`} />
      ) : (
        <rect x="4" y="4" width="32" height="32" rx="10" fill={`url(#${id})`} />
      )}
      <path d="M14 11v-2a6 6 0 0 1 12 0v2" fill="none" stroke="white" strokeWidth="2"
        strokeLinecap="round" opacity={s.shape === 'circle' ? 0 : 0.9} />
      <text x="20" y="27" textAnchor="middle" fontSize="16" fontWeight="700"
        fontFamily="system-ui, sans-serif" fill="white">{s.label}</text>
    </svg>
  )
}
