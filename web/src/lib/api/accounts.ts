import { request } from "./client"
import { acceptSession, type AuthSession } from "@/lib/auth"
import type { ImStatus } from "./messages"

/** 风控熔断：从 since 到 until（秒级时间戳）这个账号不发任何请求 */
export interface AccountBlock {
  since: number
  until: number
  reason: string
}

/** valid 有效；expired 免密续期也没成功，要重新登录；risk 触发风控；error 网络或平台出错，没判断出来 */
export type LoginState = "valid" | "expired" | "risk" | "error"

export interface LoginStatus {
  state: LoginState
  checked_at: number
  /** 这次检查时做了免密续期 */
  renewed: boolean
  message: string
  /** 保持登录到期时间（秒），没开保持登录是 null */
  keep_login_until: number | null
}

/** 从平台个人主页拉来的资料，一天拉一次；没拉到过时都是空的，fetched_at 是 null */
export interface AccountProfile {
  nick: string
  /** 头像地址（https），没有是空串 */
  avatar: string
  /** IP 属地，"广东省" */
  ip_location: string
  /** "卖家信用极好"，没有是空串 */
  seller_credit: string
  followers: number | null
  fetched_at: number | null
}

/** 本地库里数出来的概况，不请求平台 */
export interface AccountStats {
  /** 在售商品（主页上还在的） */
  on_sale: number
  /** 卖出的、待发货的订单 */
  to_ship: number
  /** 未读消息 */
  unread: number
}

export interface Account {
  id: string
  saved_at: number | null
  /** 归到这个用户名下的时间 */
  added_at: number | null
  login: LoginStatus
  block: AccountBlock | null
  profile: AccountProfile
  /** 自己写的备注，平台上看不到；没写是空串 */
  remark: string
  stats: AccountStats
  im: ImStatus
}

/**
 * 扫码登录的进度。waiting 等扫码；scanned 已扫码，等手机上确认；confirmed 正在拿凭证；done 成功，凭证已保存；
 * expired 二维码过期；canceled 手机上取消了；verify 平台要求额外身份验证；failed 其他错误
 */
export type LoginPhase =
  | "waiting"
  | "scanned"
  | "confirmed"
  | "done"
  | "expired"
  | "canceled"
  | "verify"
  | "failed"

export interface LoginProgress {
  id: string
  phase: LoginPhase
  /** 出错的原因；登录成功时是保持登录的情况 */
  message: string
  /** 登录成功后是账号 unb */
  account_id: string
}

/** 导入浏览器登录的结果 */
export interface LoginImport {
  account_id: string
  /** 保持登录到期时间（秒），这份 cookie 没开保持登录是 null */
  keep_login_until: number | null
  message: string
}

export const accountsApi = {
  /** 用户名密码登录，成功后记下访问令牌 */
  signIn: (username: string, password: string, code: string) =>
    request<AuthSession>(
      "/auth/login",
      { method: "POST", body: JSON.stringify({ username, password, code }) },
      { auth: false },
    ).then(acceptSession),

  /** 改密码：别处的登录全部作废，这个页面换一套新令牌 */
  changePassword: (oldPassword: string, newPassword: string, code: string) =>
    request<AuthSession>("/auth/password", {
      method: "POST",
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword, code }),
    }).then(acceptSession),

  setupTotp: (password: string) =>
    request<{ qr: string; secret: string; ticket: string }>("/auth/totp/setup", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),

  confirmTotp: async (ticket: string, code: string) => {
    const { recovery_code, ...session } = await request<AuthSession & { recovery_code: string }>(
      "/auth/totp/confirm",
      { method: "POST", body: JSON.stringify({ ticket, code }) },
    )
    acceptSession(session)
    return recovery_code
  },

  /** 令牌本身只在生成时给一次，这里仅返回签发和到期时间（秒） */
  pluginToken: () => request<{ created_at: number | null; expires_at: number | null }>("/auth/plugin-token"),

  /** 生成浏览器插件用的令牌，之前的作废 */
  newPluginToken: () =>
    request<{ token: string; created_at: number; expires_at: number }>("/auth/plugin-token", { method: "POST" }),

  dropPluginToken: () => request<{ ok: true }>("/auth/plugin-token", { method: "DELETE" }),

  accounts: () => request<{ accounts: Account[] }>("/accounts").then((r) => r.accounts),

  checkAccount: (account: string) =>
    request<Account>(`/accounts/${encodeURIComponent(account)}/check`, { method: "POST" }),

  unblock: (account: string) =>
    request<{ ok: boolean }>(`/accounts/${encodeURIComponent(account)}/block`, {
      method: "DELETE",
    }),

  /** 改备注（最多 20 个字），空串是清掉 */
  setRemark: (account: string, remark: string) =>
    request<Account>(`/accounts/${encodeURIComponent(account)}/remark`, {
      method: "PUT",
      body: JSON.stringify({ remark }),
    }),

  /** 移除账号：删登录凭证和归属，本地的商品、订单、消息留着 */
  removeAccount: (account: string) =>
    request<{ ok: true }>(`/accounts/${encodeURIComponent(account)}`, { method: "DELETE" }),

  /** 取一张新二维码，上一张没扫完的作废 */
  startLogin: () => request<LoginProgress & { qr_svg: string }>("/login", { method: "POST" }),

  loginProgress: (id: string) => request<LoginProgress>(`/login/${encodeURIComponent(id)}`),

  cancelLogin: (id: string) =>
    request<{ ok: boolean }>(`/login/${encodeURIComponent(id)}`, { method: "DELETE" }),

  /** 导入浏览器的登录（整串 Cookie 请求头）。后台先向平台确认能用再保存 */
  importLogin: (cookie: string) =>
    request<LoginImport>("/login/import", { method: "POST", body: JSON.stringify({ cookie }) }),
}
