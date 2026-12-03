// 登录验证控件：图形验证码 + 滑块拼图。
// 滑块 UI 来自开源 slider-captcha-js（MIT）核心实现；由于该包的 React 封装不兼容 React 19，
// 这里只使用它的原生类，自己做一个最小 React 生命周期封装。校验仍在后端完成。
import { useEffect, useRef } from 'react'
import SliderCaptcha, { type VerifyParam } from 'slider-captcha-js'
import 'slider-captcha-js/slider-captcha.css'
import { post } from '../lib/api'
import Icon from './Icon'

type Slide = {
  id: string
  bg_url: string
  puzzle_url: string
  width?: number
  height?: number
  piece_width?: number
}

type Challenge = {
  captcha_enabled?: boolean
  slide_enabled?: boolean
  captcha?: { id: string; image_url?: string | null; svg?: string | null }
  slide?: Slide
}

type Props = {
  challenge: Challenge | null
  captchaText: string
  onCaptchaTextChange: (value: string) => void
  onRefresh: () => Promise<void>
  onSlideToken: (token: string) => void
  onSlideFail: () => void
}

function SlidePanel({ slide, onToken, onFail, onRetry }: {
  slide: Slide
  onToken: (token: string) => void
  onFail: () => void
  onRetry: () => void
}) {
  const rootRef = useRef<HTMLDivElement>(null)
  const tokenRef = useRef(onToken)
  const failRef = useRef(onFail)
  const retryRef = useRef(onRetry)
  tokenRef.current = onToken
  failRef.current = onFail
  retryRef.current = onRetry

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    let instance: SliderCaptcha | undefined
    const setStatus = () => {
      const status = (instance as any)?.status as HTMLElement | undefined
      if (status && !status.classList.contains('ok') && !status.classList.contains('err')) {
        status.innerText = '向右拖动完成拼图'
      }
    }
    instance = new SliderCaptcha({
      root,
      width: slide.width || 320,
      height: slide.height || 160,
      pieceSize: slide.piece_width || 60,
      theme: 'light',
      successText: '验证成功',
      failText: '验证失败，请重试',
      request: async () => ({ bgUrl: slide.bg_url, puzzleUrl: slide.puzzle_url }),
      onVerify: async ({ x, duration, trail }: VerifyParam) => {
        const res = await post<{ slide_token?: string; slide?: Slide }>('/api/v1/login/slide/verify', {
          slide_id: slide.id, x, duration, trail,
        })
        if (res.slide_token) {
          tokenRef.current(res.slide_token)
          return
        }
        // 服务端返回了新拼图：自动换一张，同时抛错让控件显示失败反馈。
        retryRef.current()
        throw new Error('slide verify failed')
      },
      onRefresh: setStatus,
      onFail: () => failRef.current(),
    })
    setStatus()
    return () => instance?.destroy()
  }, [slide.id, slide.bg_url, slide.puzzle_url, slide.width, slide.height, slide.piece_width])

  return <div ref={rootRef} />
}

export function LoginVerification({
  challenge, captchaText, onCaptchaTextChange, onRefresh, onSlideToken, onSlideFail,
}: Props) {
  if (!challenge) return null
  const captcha = challenge.captcha
  const slide = challenge.slide
  const captchaSrc = captcha?.image_url
    || (captcha?.svg ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(captcha.svg)}` : '')

  return (
    <>
      {challenge.captcha_enabled && captcha && (
        <div>
          <label className="label">图形验证码</label>
          <div className="flex items-center gap-2">
            {captchaSrc && (
              <img src={captchaSrc} alt="图形验证码" className="h-11 w-[132px] shrink-0 rounded-xl border border-slate-200 object-cover" />
            )}
            <input
              className="input uppercase"
              value={captchaText}
              maxLength={4}
              onChange={e => onCaptchaTextChange(e.target.value)}
              placeholder="4 位字符"
            />
            <button type="button" className="icon-btn" title="刷新验证码" onClick={() => void onRefresh()}>
              <Icon name="refresh" className="h-4 w-4" />
            </button>
          </div>
        </div>
      )}

      {challenge.slide_enabled && slide && (
        <div>
          <div className="mb-2 flex items-center justify-between gap-2">
            <label className="label mb-0">滑块验证 · 拖动拼图到缺口</label>
            <button type="button" className="text-xs font-medium text-indigo-600 hover:text-indigo-700"
              onClick={() => void onRefresh()}>换一张</button>
          </div>
          <div className="fp-slider">
            <SlidePanel key={slide.id} slide={slide} onToken={onSlideToken} onFail={onSlideFail}
              onRetry={() => void onRefresh()} />
          </div>
        </div>
      )}
    </>
  )
}
