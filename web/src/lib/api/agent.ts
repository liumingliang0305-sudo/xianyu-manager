import { request } from "./client"
import type { Draft } from "./drafts"
import type { SourceSummary } from "./sources"

/** AI 助手对话带的拼多多货源（概况） */
export interface AgentGoods {
  goods_id: string
  title: string
  cover: string
  min_price_cent: number | null
  max_price_cent: number | null
}

/** AI 助手对话带的暂存（同行在闲鱼上卖的商品，概况） */
export interface AgentStashItem {
  item_id: string
  title: string
  pic_url: string
  price_cent: number
}

/** AI 助手对话带的提示词模板（概况） */
export interface AgentTemplate {
  id: number
  name: string
  content_length: number
}

/** AI 助手的一个对话。带的货源、暂存、模板删掉了：id 还在，对象是 null */
export interface AgentChatSummary {
  id: number
  /** 第一条消息的开头，还没聊是空串 */
  title: string
  pdd_goods_id: string | null
  pdd_goods: AgentGoods | null
  source_id: string | null
  source: SourceSummary | null
  stash_item_id: string | null
  stash_item: AgentStashItem | null
  template_id: number | null
  template: AgentTemplate | null
  created_at: number
  /** 最后一轮回复完的时间 */
  updated_at: number
}

/** 开对话时带什么，都可不带 */
export interface AgentChatInput {
  pdd_goods_id?: string | null
  source_id?: string | null
  stash_item_id?: string | null
  template_id?: number | null
}

export interface AgentMessage {
  role: "user" | "assistant"
  text: string
  at: number
}

export interface AgentChat extends AgentChatSummary {
  messages: AgentMessage[]
}

export interface AgentChatList {
  chats: AgentChatSummary[]
  /** 用的模型（"openai:gpt-6.1-sol"），没配好是空串 */
  model: string
  /** 模型没配好的原因，配好了是空串 */
  unavailable: string
}

/** 对话带的货源里已经下载到后台的一张图，把回复放进新草稿时可以带上 */
export interface AgentChatImage {
  sha: string
  width: number
  height: number
  /** 在原网站上的地址：拼多多的 CDN、第三方网页上的 */
  url: string
  /** pdd 拼多多货源，source 第三方货源 */
  origin: "pdd" | "source"
  /** 主图、详情图、规格图、正文图 */
  kind: string
}

/** 把回复放进新草稿时能带的图（同一张只出现一次）。暂存的同行商品的图不在里面 */
export interface AgentChatImages {
  images: AgentChatImage[]
  /** 默认带的（sha），和照货源建草稿一样：拼多多的主图，没有就是第三方货源的图，最多 9 张 */
  selected: string[]
}

/** 回复的推送：一段段的字（delta），完了是 done，调模型出错是 error（这一轮不存） */
export type AgentEvent =
  | { type: "delta"; text: string }
  | { type: "done"; message: AgentMessage | null; title: string; updated_at: number }
  | { type: "error"; code: string; message: string }

export const agentApi = {
  /** AI 助手的对话（按用户存），最近聊过的在前；带上用的模型、没配好的原因 */
  agentChats: () => request<AgentChatList>("/agent/chats"),

  agentChat: (chatId: number) => request<AgentChat>(`/agent/chats/${chatId}`),

  /** 开一个对话，拼多多、第三方货源、暂存和模板都可选。不调模型 */
  createAgentChat: (body: AgentChatInput) =>
    request<AgentChat>("/agent/chats", { method: "POST", body: JSON.stringify(body) }),

  deleteAgentChat: (chatId: number) =>
    request<{ ok: true }>(`/agent/chats/${chatId}`, { method: "DELETE" }),

  /** 把回复放进新草稿时能带的图和默认带的那几张 */
  agentChatImages: (chatId: number) => request<AgentChatImages>(`/agent/chats/${chatId}/images`),

  /**
   * 把回复当描述，在这个账号建一个发布草稿。images 是带哪几张图（按顺序，最多 9 张），
   * 只能是 agentChatImages 里的；不给是默认的那几张。去掉 emoji，不截断，不请求闲鱼
   */
  draftFromAgentChat: (account: string, chatId: number, body: { description: string; images?: string[] }) =>
    request<Draft>(`/accounts/${encodeURIComponent(account)}/agent/chats/${chatId}/draft`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
}
