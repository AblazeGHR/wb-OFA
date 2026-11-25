/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "1" 时由 src/lib/mock.ts 接管全部 /api 请求，无需后端。 */
  readonly VITE_MOCK?: string
  /** 可选的绝对 API 前缀（默认同源，走 vite proxy）。 */
  readonly VITE_API_BASE?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
