import { request } from "./client"
import type { Draft } from "./drafts"

export type ImageLayout = "original" | "square" | "portrait"

/** 搜索排序，空串是综合 */
export type SearchSort = "" | "active" | "credit" | "reduce" | "new" | "price_asc" | "price_desc"

/** 搜索的勾选项：个人闲置、包邮、全新、验货宝 */
export type SearchFilter = "personal" | "free_ship" | "brand_new" | "appraise"

export interface SearchConditions {
  keyword: string
  sort: SearchSort
  /** 只看几天内发布的：1、3、7、14，不限是 null */
  publish_days: number | null
  /** 价格区间，元的字符串，空串是不限 */
  min_price: string
  max_price: string
  filters: SearchFilter[]
}

/** 搜索结果里的一件商品（别人的） */
export interface SearchItem {
  item_id: string
  title: string
  price_cent: number
  /** 卖家填的原价，没填是 null */
  orig_price_cent: number | null
  pic_url: string
  /** 发货地，一般是省或市 */
  area: string
  seller_nick: string
  want_count: number | null
  published_at: number | null
  free_ship: boolean
  /** 成色、品牌、属性、降价这些标签 */
  tags: string[]
  /** "卖家信用极好"、"回复超快"这些 */
  seller_tags: string[]
  url: string
}

export interface SearchResult {
  items: SearchItem[]
  page: number
  has_next: boolean
  /** 平台说一共找到多少条（不一定都翻得到） */
  total: number | null
}

/**
 * 暂存的一件：搜到时搜索结果里的样子，加上用哪个词搜到的，和浏览器插件拿来的商品详情。按用户存，名下账号共用。
 * 详情由插件在用户自己的 Chrome 里打开商品页拿（后台调别人商品的详情一调就要滑块）。
 * 还没拿到时 detail_at 是 null，description、images 是空的
 */
export interface StashItem extends SearchItem {
  keyword: string
  /** 卖家写的完整描述 */
  description: string
  /** 全部图片的地址（阿里 CDN） */
  images: string[]
  browse_count: number | null
  collect_count: number | null
  /** 0 在售，1 已卖出 */
  status: number | null
  /** 平台给的状态文字 */
  status_text: string
  /** 上次拿到详情的时间 */
  detail_at: number | null
  /** 第一次暂存的时间 */
  saved_at: number
  /** 最近一次暂存（同一件再存一次是更新成那次搜到的样子） */
  updated_at: number
}

export const searchApi = {
  /** 用这个账号搜闲鱼上的商品，一页 30 条，会请求闲鱼 */
  search: (account: string, conditions: SearchConditions, page: number) =>
    request<SearchResult>(`/accounts/${encodeURIComponent(account)}/search`, {
      method: "POST",
      body: JSON.stringify({ ...conditions, page }),
    }),

  /** 暂存的商品，最近暂存的在前 */
  stash: () => request<{ items: StashItem[] }>("/search/stash").then((r) => r.items),

  /** 暂存搜索结果里的一条，不请求闲鱼。已经暂存过的更新成这次的样子 */
  stashItem: (item: SearchItem, keyword: string) =>
    request<{ item: StashItem; added: boolean }>("/search/stash", {
      method: "POST",
      body: JSON.stringify({ ...item, keyword }),
    }).then((r) => r.item),

  /** 存浏览器插件拿到的商品详情（pc.detail 的 itemDO，原样转交），不请求闲鱼。返回更新后的这一件 */
  saveStashDetail: (itemId: string, item: Record<string, unknown>) =>
    request<StashItem>(`/search/stash/${encodeURIComponent(itemId)}/detail`, {
      method: "POST",
      body: JSON.stringify({ item }),
    }),

  resolveItemLink: (text: string) =>
    request<{ item_id: string; item: StashItem | null }>("/search/link", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),

  importItemDetail: (itemId: string, item: Record<string, unknown>) =>
    request<StashItem>(`/search/stash/${encodeURIComponent(itemId)}/import`, {
      method: "POST",
      body: JSON.stringify({ item }),
    }),

  draftFromStash: (account: string, itemId: string, images: string[], layout: ImageLayout) =>
    request<Draft>(`/accounts/${encodeURIComponent(account)}/search/stash/${encodeURIComponent(itemId)}/draft`, {
      method: "POST",
      body: JSON.stringify({ images, layout }),
    }),

  /** 移出暂存，本来就不在的也算成功 */
  unstashItem: (itemId: string) =>
    request<{ removed: boolean }>(`/search/stash/${encodeURIComponent(itemId)}`, {
      method: "DELETE",
    }),
}
