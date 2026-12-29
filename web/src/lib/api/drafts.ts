import { request } from "./client"
import { draftsPath } from "./paths"

/** 邮费：包邮、按距离计费、一口价、无需邮寄；keep 是编辑的商品沿用原来的（App 里设的运费模板之类） */
export type PostMode = "free" | "distance" | "fixed" | "none" | "keep"

/** 发货地，闲鱼的 itemAddrDTO 原样，存进草稿 */
export interface Address {
  area: string
  city: string
  divisionId: number | string
  gps: string
  poiId: string
  poiName: string
  prov: string
}

/** 可选的发货地：上次用的排第一，后面是常用地址 */
export interface AddressOption {
  key: string
  name: string
  /** 省市区和详细地址 */
  detail: string
  address: Address
}

/** 草稿里的一张图。url 是闲鱼上的地址（传过的，或者编辑的商品原有的），null 是还只在后台服务器上 */
export interface DraftImage {
  sha: string
  width: number
  height: number
  url: string | null
}

/** 闲鱼推荐的分类或属性（品牌、成色……），selected 是选中的 key */
export interface DraftProperty {
  id: string
  name: string
  multiple: boolean
  options: { key: string; name: string }[]
  selected: string[]
}

/** 本地词表的档位：strong 强提醒、weak 弱提醒、info 告知。都只提醒，不拦发布 */
export type WordLevel = "strong" | "weak" | "info"
/** 词的依据：官方规则、法律、开源项目、卖家经验 */
export type WordBasis = "official" | "law" | "opensource" | "experience"

/** 本地词表在描述里命中的一处。start、end 是在保存的描述里的位置 */
export interface WordHit {
  text: string
  start: number
  end: number
  /** 词表里的词；正则、组合规则是规则名（"手机号"、"加 + 微信 / QQ"） */
  rule: string
  category: string
  category_name: string
  level: WordLevel
  basis: WordBasis
  suggest: string | null
  /** 这一类为什么要注意 */
  note: string | null
}

/** 上次查平台违禁词的结果。ok 为假是没查成（error 是原因），发布时还会再查 */
export interface PlatformWordsResult {
  /** 查的是不是现在保存的描述 */
  current: boolean
  checked_at: number
  ok: boolean
  error?: string
  words?: string[]
  /** 平台说不让发（forbidPublish） */
  forbid?: boolean
  /** 发布时会不会被拦：命中了词就拦，不看 forbid */
  blocked?: boolean
  msg?: string
}

export interface PlatformWords {
  /** 描述有内容、还没按现在的描述查过（编辑的商品描述没改时不用查） */
  needed: boolean
  result: PlatformWordsResult | null
}

export interface Draft {
  id: number
  description: string
  price_cent: number | null
  orig_price_cent: number | null
  post_mode: PostMode
  /** 一口价的邮费 */
  post_price_cent: number | null
  /** 编辑的商品原来的邮费对不上四种选法，可以选 keep 沿用 */
  post_keep: boolean
  take_self: boolean
  images: DraftImage[]
  /** 分类名，还没推荐过是 null */
  category: string | null
  /** 第一项是分类（id "-10000"），后面是属性 */
  properties: DraftProperty[]
  /** 编辑的商品还没重新推荐时，它现在的属性（不含分类） */
  labels: { name: string; value: string }[]
  /** 网页端不支持发布的东西（要填 3C 证书编号之类），有就发不了 */
  unsupported: string[]
  web_unsupported: boolean
  /** 本地词表查保存的描述，按位置排 */
  word_hits: WordHit[]
  platform_words: PlatformWords
  address: Address | null
  /** 发布成功后的商品 ID；编辑草稿提交成功后是改的那个商品 */
  item_id: string | null
  /** 编辑已有商品的草稿：改的是哪个商品。发新商品的是 null */
  edit_item_id: string | null
  /** 重新上架的草稿：照哪个商品抄的，发布出去是一个新商品。别的是 null */
  relist_item_id: string | null
  /** 照拼多多货源建的草稿：哪个拼多多商品 */
  pdd_goods_id: string | null
  /** 上次发布（提交）失败的原因 */
  error: string | null
  created_at: number
  updated_at: number
  published_at: number | null
}

/** 保存草稿时整个提交的表单；价格是元的字符串，空是没填 */
export interface DraftForm {
  description: string
  price: string | null
  orig_price: string | null
  post_mode: PostMode
  post_price: string | null
  take_self: boolean
  /** 图片的顺序（sha） */
  images: string[]
  address: Address | null
}

export const draftsApi = {
  drafts: (account: string) => request<{ drafts: Draft[] }>(draftsPath(account)).then((r) => r.drafts),

  createDraft: (account: string) => request<Draft>(draftsPath(account), { method: "POST" }),

  getDraft: (account: string, draftId: number) => request<Draft>(`${draftsPath(account)}/${draftId}`),

  /** 还没发布（提交）的草稿，编辑商品的也在里面，最近改过的在前 */
  pendingDrafts: (account: string) =>
    request<{ drafts: Draft[] }>(`${draftsPath(account)}?pending=true`).then((r) => r.drafts),

  /** 只换描述，别的不动；去掉 emoji，不截断。已经发布、提交的草稿不能换 */
  setDraftDescription: (account: string, draftId: number, description: string) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/description`, {
      method: "PUT",
      body: JSON.stringify({ description }),
    }),

  /** 保存表单，整个提交 */
  updateDraft: (account: string, draftId: number, form: DraftForm) =>
    request<Draft>(`${draftsPath(account)}/${draftId}`, {
      method: "PUT",
      body: JSON.stringify(form),
    }),

  /** 删草稿（已经发出去的商品不受影响） */
  deleteDraft: (account: string, draftId: number) =>
    request<{ ok: true }>(`${draftsPath(account)}/${draftId}`, { method: "DELETE" }),

  /** 加一张图：请求体就是图片文件，后台转成 JPEG 存在服务器上 */
  addDraftImage: (account: string, draftId: number, file: File) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/images`, {
      method: "POST",
      body: file,
      headers: { "content-type": file.type || "application/octet-stream" },
    }),

  removeDraftImage: (account: string, draftId: number, sha: string) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/images/${sha}`, { method: "DELETE" }),

  /** 按描述推荐分类和属性（会请求闲鱼），之前选过的带着 */
  recommend: (account: string, draftId: number) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/recommend`, { method: "POST" }),

  /** 改一项分类或属性，闲鱼按新的选择刷新别的属性（会请求闲鱼） */
  chooseLabel: (account: string, draftId: number, propertyId: string, keys: string[]) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/labels`, {
      method: "PUT",
      body: JSON.stringify({ property_id: propertyId, keys }),
    }),

  /** 发到闲鱼：查发布限制和违禁词、传图、发布。编辑草稿是把改动提交上去，force：改价超过保护线也提交 */
  publish: (account: string, draftId: number, force = false) =>
    request<Draft>(`${draftsPath(account)}/${draftId}/publish`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),

  /**
   * 查一次平台违禁词（会请求闲鱼），结果记在草稿上；描述没变不再查，force 是描述没变也查。
   * skipped 是没查的原因（账号熔断、登录失效、请求太多），查失败了不报错、记在草稿上
   */
  checkWords: (account: string, draftId: number, force = false) =>
    request<{ draft: Draft; skipped: string | null }>(`${draftsPath(account)}/${draftId}/words`, {
      method: "POST",
      body: JSON.stringify({ force }),
    }),

  /** 闲鱼账号里上次用的地址和常用地址（会请求闲鱼）；search：后台配了高德 key，能按名字搜 */
  addresses: (account: string) =>
    request<{ addresses: AddressOption[]; search: boolean }>(
      `/accounts/${encodeURIComponent(account)}/publish/addresses`,
    ),

  /** 按名字搜发货地（后台用高德搜，不请求闲鱼），最多 10 个 */
  searchPlaces: (keyword: string) =>
    request<{ places: AddressOption[] }>(
      `/publish/places?q=${encodeURIComponent(keyword)}`,
    ).then((r) => r.places),
}
