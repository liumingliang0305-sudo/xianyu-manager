import { request } from "./client"
import { convPath } from "./paths"

export type ImState = "connecting" | "online" | "waiting" | "stopped" | "off"

export interface ImStatus {
  state: ImState
  since: number | null
  message: string
  /**
   * 停下以后要做的：login 重新登录；unblock 完成验证后解除熔断；reconnect 手动重新连接；
   * elsewhere 另一个 xym serve 在连这个账号，关掉它（这边会自动接上）
   */
  needs: "login" | "unblock" | "reconnect" | "elsewhere" | null
}

export interface Conversation {
  account_id: string
  cid: string
  peer_id: string
  peer_name: string
  /** 会话类型，"1" 是商品会话；只存和人的聊天 */
  biz_type: string
  item_id: string
  item_title: string
  item_pic: string
  order_id: string
  unread: number
  updated_at: number | null
  fetched_at: number | null
  /** 平台上还有没有更早的消息，没往前翻过是 null */
  older_more: boolean | null
  first_seen_at: number
  last_text: string
  last_sender_id: string
  last_sent_at: number | null
  /** 平台上有本地还没拉的消息，打开时补拉 */
  stale: boolean
}

export interface ChatMessage {
  account_id: string
  message_id: string
  cid: string
  sender_id: string
  sender_name: string
  sent_at: number | null
  /** 1 是文本，别的类型 text 是平台给的摘要 */
  content_type: number | null
  text: string
  item_id: string
  received_at: number
  /** 这个账号自己发的 */
  mine: boolean
  /** 图片消息里的图，别的类型是空数组 */
  images: ChatImage[]
  /** 自己发的消息对方读了没有；对方发的、或者平台没说的是 null */
  read: boolean | null
}

/** 聊天里的一张图：阿里 CDN 的地址和原图宽高（像素） */
export interface ChatImage {
  url: string
  width: number | null
  height: number | null
}

export const messagesApi = {
  conversations: (account: string) =>
    request<{ conversations: Conversation[]; im: ImStatus }>(
      `/accounts/${encodeURIComponent(account)}/conversations`,
    ),

  /** 本地库里最新的 limit 条（按时间正序）；local_more：本地还有更早的 */
  messages: (account: string, cid: string, limit: number) =>
    request<{ conversation: Conversation; messages: ChatMessage[]; local_more: boolean }>(
      `${convPath(account, cid)}/messages?limit=${limit}`,
    ),

  /** 向平台拉：最新的消息（补上本地缺的），或者往前翻一页。要即时消息在线 */
  fetchMessages: (account: string, cid: string, older: boolean) =>
    request<{ added: number; older_more: boolean | null }>(`${convPath(account, cid)}/fetch`, {
      method: "POST",
      body: JSON.stringify({ older }),
    }),

  /**
   * 发一条文本消息，返回存进本地库的这条。要即时消息在线，只能发商品会话。
   * 出错 code 是 send_uncertain 时消息可能已经发出去了，别急着重发
   */
  sendMessage: (account: string, cid: string, text: string) =>
    request<{ message: ChatMessage }>(`${convPath(account, cid)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }).then((r) => r.message),

  /** 看过了：清掉平台上这个会话的红点，本地未读清零（不给对方发已读回执）。返回清之前的未读数 */
  markRead: (account: string, cid: string) =>
    request<{ cleared: number }>(`${convPath(account, cid)}/read`, { method: "POST" }),

  reconnectIm: (account: string) =>
    request<ImStatus>(`/accounts/${encodeURIComponent(account)}/im/reconnect`, {
      method: "POST",
    }),
}
