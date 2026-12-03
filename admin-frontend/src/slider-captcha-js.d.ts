declare module 'slider-captcha-js' {
  export interface VerifyParam {
    duration: number
    trail: [number, number][]
    targetType: 'puzzle' | 'button'
    x: number
    [key: string]: any
  }

  export interface SliderCaptchaOptions {
    root?: HTMLElement | string | null
    width?: number | string
    height?: number
    pieceSize?: number
    tolerance?: number
    imageUrl?: string | null
    fit?: 'cover' | 'contain' | 'stretch'
    crossOrigin?: string | null
    theme?: 'light' | 'dark'
    onSuccess?: () => void
    onFail?: () => void
    onRefresh?: () => void
    onVerify?: (data: VerifyParam) => Promise<any>
    request?: () => Promise<{ bgUrl: string; puzzleUrl: string }>
    successText?: string
    failText?: string
  }

  export default class SliderCaptcha {
    constructor(options?: SliderCaptchaOptions)
    refresh(): Promise<void>
    destroy(): void
  }
}

declare module 'slider-captcha-js/slider-captcha.css'
