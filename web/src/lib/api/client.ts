import { accessToken, tokenRejected } from "@/lib/auth"

export class ApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

function withToken(init: RequestInit | undefined, token: string | null): RequestInit {
  return {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
  }
}

async function isTokenRejected(resp: Response): Promise<boolean> {
  if (resp.status !== 401) return false
  const body = await resp.clone().json().catch(() => null)
  return body?.code === "unauthenticated"
}

/** 带上访问令牌的 fetch。接口说令牌不行了（401 unauthenticated），换一个新的再试一次 */
export async function authorizedFetch(url: string, init?: RequestInit): Promise<Response> {
  const token = await accessToken()
  const resp = await fetch(url, withToken(init, token))
  if (!token || !(await isTokenRejected(resp))) return resp
  const fresh = await tokenRejected()
  return fresh ? fetch(url, withToken(init, fresh)) : resp
}

export async function request<T>(path: string, init?: RequestInit, { auth = true } = {}): Promise<T> {
  let resp: Response
  try {
    resp = auth
      ? await authorizedFetch(`/api${path}`, init)
      : await fetch(`/api${path}`, withToken(init, null))
  } catch {
    throw new ApiError(0, "network", "连不上后台，确认 uv run xym serve 在运行")
  }
  const body = await resp.json().catch(() => null)
  if (!resp.ok) {
    const message =
      body?.message ?? (typeof body?.detail === "string" ? body.detail : null) ?? `请求失败（HTTP ${resp.status}）`
    throw new ApiError(resp.status, body?.code ?? "http_error", message)
  }
  return body as T
}

/** 给用户看的错误说明：几类需要人处理的错误给出下一步怎么做。 */
export function errorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : String(error)
  switch (error.code) {
    case "auth_required":
      return "闲鱼登录已失效，请重新登录"
    case "risk_control":
      return "触发了闲鱼风控，账号已自动暂停请求。先到闲鱼 App 或网页完成验证"
    case "circuit_open":
      return `${error.message}。在闲鱼 App 或网页完成验证后，可以在页面顶部提前解除`
    default:
      return error.message
  }
}
