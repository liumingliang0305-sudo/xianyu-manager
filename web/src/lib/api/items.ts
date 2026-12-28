import { request } from "./client"
import { itemsPath } from "./paths"
import type { Draft } from "./drafts"

export interface Item {
  account_id: string
  item_id: string
  title: string
  price_cent: number
  status: number
  category_id: number | null
  pic_url: string
  want_count: number | null
  browse_count: number | null
  collect_count: number | null
  /** 上次存插件拿来的想要、浏览、收藏的时间（秒），没拿过是 null */
  stats_at: number | null
  on_platform: boolean
  first_seen_at: number
  synced_at: number
  relist_at: number | null
  /**
   * 闲鱼说这个商品网页端发布、编辑不了（图书这类分类）时那次的原因，页面不再让点重新上架、编辑。
   * 从改动记录里看，商品列表才有；没碰到过是 null
   */
  web_blocked?: string | null
}

/**
 * 商品现在的描述、图片、价格、库存，后台用卖家自己的编辑页接口（editDetail）拉的。
 * 想要、浏览、收藏不在这里，看 Item 上本地存的
 */
export interface ItemDetail {
  item_id: string
  desc: string
  /** 没有是 0 */
  price_cent: number
  orig_price_cent: number
  quantity: number
  image_urls: string[]
  /** 多规格商品：这里的价格不一定是主页上显示的那个，页面显示 Item 上的 */
  multi_sku: boolean
}

export interface ItemOp {
  id: number
  account_id: string
  /** 发布失败时还没有商品 ID，是空串 */
  item_id: string
  /** desc 是以前的"改描述"，现在改描述走编辑（edit），旧记录还在 */
  action: "price" | "desc" | "edit" | "downshelf" | "delete" | "publish" | "relist"
  detail: {
    from?: number | string
    to?: number | string
    orig_to?: number
    /** 发布、编辑、重新上架：从哪个草稿提交的；price 是发布的售价（分） */
    draft_id?: number
    price?: number | null
    /** 重新上架：照哪个商品抄的 */
    from_item?: string
    automatic?: boolean
    /** 编辑：改了哪几块（"描述"、"图片"、"价格"……）；改了价格时 from、to 是新旧售价 */
    fields?: string[]
    /** 失败是因为闲鱼说这个商品网页端发布、编辑不了 */
    web_unsupported?: boolean
  }
  ok: boolean
  error: string | null
  created_at: number
}

export interface SyncResult {
  added: string[]
  updated: string[]
  gone: string[]
}

export const itemsApi = {
  items: (account: string) =>
    request<{ items: Item[]; last_synced_at: number | null }>(
      `${itemsPath(account)}?include_gone=true`,
    ),

  /** 把主页上的商品列表同步到本地库。浏览、收藏不在列表里，不拉 */
  sync: (account: string) => request<SyncResult>(`${itemsPath(account)}/sync`, { method: "POST" }),

  /** 描述、图片、价格、库存，会请求一次闲鱼（卖家自己的 editDetail，不是买家看的商品详情接口） */
  detail: (account: string, itemId: string) =>
    request<ItemDetail>(`${itemsPath(account)}/${itemId}/detail`),

  /** 存浏览器插件拿到的想要、浏览、收藏（pc.detail 的 itemDO，原样转交），不请求闲鱼。返回更新后的这一件 */
  saveItemStats: (account: string, itemId: string, item: Record<string, unknown>) =>
    request<Item>(`${itemsPath(account)}/${itemId}/stats`, {
      method: "POST",
      body: JSON.stringify({ item }),
    }),

  changePrice: (
    account: string,
    itemId: string,
    body: { price: string; orig_price?: string; force?: boolean },
  ) =>
    request<{ old_price_cent: number; price_cent: number }>(`${itemsPath(account)}/${itemId}/price`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** 这个商品的编辑草稿，没有就按闲鱼上现在的样子建一个（会请求一次闲鱼） */
  editItem: (account: string, itemId: string) =>
    request<Draft>(`${itemsPath(account)}/${itemId}/edit`, { method: "POST" }),

  /** 照下架、卖掉的商品抄一个发新商品的草稿，有没发的就接着用（没有时请求一次闲鱼）；publish 是抄完直接发 */
  relistItem: (account: string, itemId: string, publish = false) =>
    request<Draft>(`${itemsPath(account)}/${itemId}/relist`, {
      method: "POST",
      body: JSON.stringify({ publish }),
    }),

  downshelf: (account: string, itemId: string) =>
    request<{ ok: true }>(`${itemsPath(account)}/${itemId}/downshelf`, { method: "POST" }),

  remove: (account: string, itemId: string) =>
    request<{ ok: true }>(`${itemsPath(account)}/${itemId}`, { method: "DELETE" }),

  ops: (account: string, itemId?: string) =>
    request<{ ops: ItemOp[] }>(
      `/accounts/${encodeURIComponent(account)}/item-ops${itemId ? `?item_id=${itemId}` : ""}`,
    ).then((r) => r.ops),
}
