import { request } from "./client"
import { ordersPath, autoSyncPath } from "./paths"

/** 卖出的（当前账号是卖家）还是买到的 */
export type OrderSide = "sold" | "bought"

/** 自动同步的三种：商品、卖出的还没结束的订单、买到的订单 */
export type SyncJob = "items" | OrderSide

/** 谁触发的：定时、打开页面、交易消息、手动 */
export type SyncTrigger = "schedule" | "visit" | "message" | "manual"

export type RelistMode = "off" | "immediate" | "after_1h"

export interface SyncSettings {
  enabled?: boolean
  interval?: number
  relist_mode?: RelistMode
}

export interface SyncJobStatus {
  relist_mode: RelistMode
  job: SyncJob
  enabled: boolean
  /** 定时同步的间隔，秒 */
  interval: number
  /** 上次跑完的时间，成功失败都算 */
  last_run_at: number | null
  last_ok_at: number | null
  last_trigger: SyncTrigger | null
  /** 上次失败的原因，成功了是 null */
  last_error: string | null
  /** 上次成功时各项几个：added、updated、gone（商品）或 changed、failed（订单） */
  last_result: Record<string, number>
  /** 下次定时同步的时间，null 是马上 */
  next_run_at: number | null
  running: boolean
}

export interface AutoSyncState {
  /** 后台开没开自动同步（xym serve 才开） */
  active: boolean
  /** 账号现在为什么不自动同步（熔断、登录失效、碰到过风控），能同步时是 null */
  paused: string | null
  /** 能选的定时间隔，秒 */
  intervals: number[]
  jobs: SyncJobStatus[]
}

/** 后端按平台的状态文字归类，认不出的是 other */
export type OrderStatus = "unpaid" | "to_ship" | "shipped" | "done" | "closed" | "refund" | "other"

export interface Order {
  account_id: string
  order_id: string
  side: OrderSide
  item_id: string
  title: string
  pic_url: string
  status: OrderStatus
  status_text: string
  price_cent: number | null
  quantity: number
  /** 对方：卖出的是买家，买到的是卖家 */
  peer_id: string
  peer_nick: string
  created_at: number | null
  first_seen_at: number
  synced_at: number
  delivery_status: "sent" | "uncertain" | null
}

export interface OrderDetail {
  order_id: string
  item_id: string
  status: OrderStatus
  status_title: string
  status_desc: string
  steps: { title: string; done: boolean; time: number | null }[]
  title: string
  pic_url: string
  sku: string
  quantity: number
  amount_title: string
  amount_cent: number | null
  /** 金额明细，含平台扣的软件服务费（负数） */
  bills: { title: string; cent: number | null }[]
  /** 卖家视角的"预估到手" */
  income_title: string
  income_cent: number | null
  fields: { title: string; value: string }[]
  receiver_name: string
  receiver_phone: string
  receiver_address: string
  /** 平台给当前账号显示的按钮，比如"修改价格" */
  actions: string[]
  /** 当前账号是不是卖家；平台没给时是 null */
  seller: boolean | null
  /** 对方：卖出的是买家，买到的是卖家 */
  peer_id: string
  peer_nick: string
  created_at: number | null
}

/** 订单改价里的一项（商品价格、运费……），key 是提交时的字段名 */
export interface PriceField {
  key: string
  name: string
  price_cent: number | null
}

export interface OrderOp {
  id: number
  account_id: string
  order_id: string
  action: "price"
  detail: {
    from?: number
    to?: number
    fields?: { key: string; name: string; from: number | null; to: number }[]
  }
  ok: boolean
  error: string | null
  created_at: number
}

export interface OrderSyncResult {
  /** list：整页拉的（我买到的，或专业卖家的卖家工作台）；detail：逐个刷新了本地还没结束的卖出订单 */
  source: "list" | "detail"
  added: string[]
  updated: string[]
  changed: string[]
  failed: string[]
}

/** 从本地存的消息里补订单（卖出的、买到的）的结果：found 消息里有几笔，每笔落在后面一组 */
export interface OrderScanResult {
  found: number
  /** 新记下的 */
  added: string[]
  /** 本地已经有、刷新了一次的 */
  updated: string[]
  /** 本地已经结束（交易成功、已关闭），没再拉 */
  skipped: string[]
  /** 平台查不到 */
  missing: string[]
  /** 平台报错 */
  failed: string[]
}

/**
 * 即时消息的连接状态。connecting 正在连；online 在线，新消息实时收；waiting 断了，等着重连；
 * stopped 停了，needs 说要人做什么；off 后台没开即时消息（只有 xym serve 会连）
 */

export const ordersApi = {
  orders: (account: string) =>
    request<{ orders: Order[]; last_synced_at: number | null }>(ordersPath(account)),

  addOrder: (account: string, order: string) =>
    request<{ order: Order; added: boolean }>(ordersPath(account), {
      method: "POST",
      body: JSON.stringify({ order }),
    }),

  removeOrder: (account: string, orderId: string) =>
    request<{ ok: true }>(`${ordersPath(account)}/${orderId}`, { method: "DELETE" }),

  /** 刷新一边的订单：买到的整页同步"我买到的"；卖出的个人卖家逐个刷新还没结束的 */
  syncOrders: (account: string, side: OrderSide) =>
    request<OrderSyncResult>(`${ordersPath(account)}/sync`, {
      method: "POST",
      body: JSON.stringify({ side }),
    }),

  autoSync: (account: string) => request<AutoSyncState>(autoSyncPath(account)),

  /** 打开了页面：这几种数据旧了后台就同步一次（在后台跑，马上返回），同步完通过推送流通知 */
  visitAutoSync: (account: string, jobs: SyncJob[]) =>
    request<AutoSyncState>(`${autoSyncPath(account)}/visit`, {
      method: "POST",
      body: JSON.stringify({ jobs }),
    }),

  /** 开关一种自动同步、改定时的间隔（秒） */
  configureAutoSync: (account: string, job: SyncJob, body: SyncSettings) =>
    request<AutoSyncState>(`${autoSyncPath(account)}/${job}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  /** 从本地存的消息里找订单（卖出的、买到的），逐笔拉详情记下来（会请求闲鱼，订单多时要一会儿） */
  scanOrders: (account: string) =>
    request<OrderScanResult>(`${ordersPath(account)}/scan`, { method: "POST" }),

  orderDetail: (account: string, orderId: string) =>
    request<OrderDetail>(`${ordersPath(account)}/${orderId}/detail`),

  orderPriceFields: (account: string, orderId: string) =>
    request<{ fields: PriceField[] }>(`${ordersPath(account)}/${orderId}/price-fields`).then(
      (r) => r.fields,
    ),

  changeOrderPrice: (
    account: string,
    orderId: string,
    body: { fees: Record<string, string>; force?: boolean },
  ) =>
    request<{ old_price_cent: number; price_cent: number }>(
      `${ordersPath(account)}/${orderId}/price`,
      { method: "POST", body: JSON.stringify(body) },
    ),

  orderOps: (account: string, orderId?: string) =>
    request<{ ops: OrderOp[] }>(
      `/accounts/${encodeURIComponent(account)}/order-ops${orderId ? `?order_id=${orderId}` : ""}`,
    ).then((r) => r.ops),
}
