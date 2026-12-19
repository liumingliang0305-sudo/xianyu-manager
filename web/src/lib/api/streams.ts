import { ApiError, authorizedFetch } from "./client"
import type { AgentEvent } from "./agent"

/** 断了以后过多久重连 */
const STREAM_RETRY_MS = 3000

/**
 * 订阅新消息推送（Server-Sent Events）：新消息、补拉完、连接状态变了都会推一条。
 * 用 fetch 读而不是 EventSource：EventSource 带不了 Authorization 头，令牌只能放进网址，会被记进访问日志。
 * 连上时调 onOpen；断了过一会儿自己重连（令牌过期了先换新的）；没登录、账号不归自己了就不再连。signal 中止时停。
 */
export async function subscribeMessages(
  account: string,
  signal: AbortSignal,
  onOpen: () => void,
  onEvent: (type: string, data: string) => void,
) {
  const url = `/api/accounts/${encodeURIComponent(account)}/messages/stream`
  while (!signal.aborted) {
    try {
      const resp = await authorizedFetch(url, { signal, headers: { accept: "text/event-stream" } })
      if (resp.status === 401 || resp.status === 404) return
      if (resp.ok && resp.body) {
        onOpen()
        await readEvents(resp.body, onEvent)
      }
    } catch {
      // 网络断了、后台重启了，或者是中止了
    }
    if (signal.aborted) return
    await new Promise((resolve) => setTimeout(resolve, STREAM_RETRY_MS))
  }
}

/** 按 SSE 的格式拆事件：空行分隔，event: 是类型，data: 是内容；": ping" 这种注释行没有 data，跳过 */
async function readEvents(
  body: ReadableStream<Uint8Array>,
  onEvent: (type: string, data: string) => void,
) {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""
  for (;;) {
    const { value, done } = await reader.read()
    if (done) return
    buffer += decoder.decode(value, { stream: true })
    let end = buffer.indexOf("\n\n")
    while (end >= 0) {
      let type = "message"
      const data: string[] = []
      for (const line of buffer.slice(0, end).split("\n")) {
        if (line.startsWith("event:")) type = line.slice(6).trim()
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""))
      }
      if (data.length) onEvent(type, data.join("\n"))
      buffer = buffer.slice(end + 2)
      end = buffer.indexOf("\n\n")
    }
  }
}

/**
 * 在 AI 助手的对话里发一条消息，回复一段段推回来（Server-Sent Events，和消息推送一样用 fetch 读）。
 * 还没开始推就出错的（模型没配好、消息是空的）抛 ApiError；推完了返回。signal 中止时不再读。
 */
export async function streamAgentReply(
  chatId: number,
  text: string,
  signal: AbortSignal,
  onEvent: (event: AgentEvent) => void,
) {
  let resp: Response
  try {
    resp = await authorizedFetch(`/api/agent/chats/${chatId}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
      headers: { accept: "text/event-stream" },
      signal,
    })
  } catch (error) {
    if (signal.aborted) throw error
    throw new ApiError(0, "network", "连不上后台，确认 uv run xym serve 在运行")
  }
  if (!resp.ok || !resp.body) {
    const body = await resp.json().catch(() => null)
    throw new ApiError(resp.status, body?.code ?? "http_error", body?.message ?? `请求失败（HTTP ${resp.status}）`)
  }
  await readEvents(resp.body, (_, data) => onEvent(JSON.parse(data) as AgentEvent))
}
