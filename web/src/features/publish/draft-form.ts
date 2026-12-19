import { type Address, type Draft, type DraftForm, type PostMode } from "@/lib/api"
import { parseYuan } from "@/lib/format"

export const MAX_IMAGES = 9
/** 闲鱼的描述最多多少字（和 xianyu_core/publish.py 一样按码点数）。超出的标红，不截，删到这么多才能发 */
export const MAX_DESC = 1500
/** 停止输入多久以后自动保存 */
export const SAVE_DELAY_MS = 800
/**
 * 描述保存好以后再等多久查平台违禁词。本地词表随保存一起查（不请求闲鱼）；平台检查算读接口的限流，
 * 所以等描述真停下来：打字时一直在改、不查，停手 0.8 秒保存，再过这么久没改才查，同一段描述只查一次
 */
export const WORDS_DELAY_MS = 2000
export const ACCEPT = "image/jpeg,image/png,image/webp,image/gif,image/bmp"
/** 与 xianyu_core/publish.py 一致，去掉 emoji 及其组合符，保留普通数字、中文和单位。 */
const EMOJI = /[#*0-9]\uFE0F?\u20E3|[\u00A9\u00AE\u203C\u2049\u2122\u2139\u2194-\u2199\u21A9-\u21AA\u231A-\u231B\u2328\u23CF\u23E9-\u23F3\u23F8-\u23FA\u24C2\u25AA-\u25AB\u25B6\u25C0\u25FB-\u25FE\u2600-\u27BF\u2934-\u2935\u2B00-\u2BFF\u3030\u303D\u3297\u3299\u{1F000}-\u{1FAFF}]/gu
const EMOJI_COMPONENT = /\u200D|\u20E3|\uFE0E|\uFE0F|[\u{E0020}-\u{E007F}]/gu
export const stripEmoji = (text: string) => text.replace(EMOJI, "").replace(EMOJI_COMPONENT, "")

export const POST_OPTIONS: { value: PostMode; label: string }[] = [
  { value: "free", label: "包邮" },
  { value: "distance", label: "按距离计费" },
  { value: "fixed", label: "一口价" },
  { value: "none", label: "无需邮寄" },
]
/** 编辑的商品原来的邮费对不上上面四种时才有 */
export const KEEP_POST = { value: "keep", label: "沿用原来的" } as const

export interface FormState {
  description: string
  price: string
  origPrice: string
  postMode: PostMode
  postPrice: string
  takeSelf: boolean
  address: Address | null
}

function centText(cents: number | null): string {
  return cents == null ? "" : String(cents / 100)
}

export function fromDraft(draft: Draft): FormState {
  return {
    description: stripEmoji(draft.description),
    price: centText(draft.price_cent),
    origPrice: centText(draft.orig_price_cent),
    postMode: draft.post_mode,
    postPrice: centText(draft.post_price_cent),
    takeSelf: draft.take_self,
    address: draft.address,
  }
}

/** 价格框里的错，没错是空对象。空着不算错（售价到发布时才必填） */
export function priceErrors(form: FormState): Partial<Record<"price" | "origPrice" | "postPrice", string>> {
  const errors: Partial<Record<"price" | "origPrice" | "postPrice", string>> = {}
  const bad = (text: string) => text.trim() !== "" && parseYuan(text) == null
  if (bad(form.price)) errors.price = "写数字，最多两位小数"
  else if (form.price.trim() && parseYuan(form.price) === 0) errors.price = "售价要大于 0"
  if (bad(form.origPrice)) errors.origPrice = "写数字，最多两位小数"
  if (form.postMode === "fixed") {
    const post = parseYuan(form.postPrice)
    if (bad(form.postPrice)) errors.postPrice = "写数字，最多两位小数"
    else if (post != null && (post === 0 || post > 100000)) errors.postPrice = "要大于 0、不超过 1000 元"
  }
  return errors
}

export function toPayload(form: FormState, images: string[]): DraftForm {
  const yuanOrNull = (text: string) => (text.trim() ? text.trim() : null)
  return {
    description: form.description,
    price: yuanOrNull(form.price),
    orig_price: yuanOrNull(form.origPrice),
    post_mode: form.postMode,
    post_price: form.postMode === "fixed" ? yuanOrNull(form.postPrice) : null,
    take_self: form.takeSelf,
    images,
    address: form.address,
  }
}

/** 发布前还差什么（本地能看出来的），空数组表示可以点发布 */
export function missing(draft: Draft, form: FormState): string[] {
  const lacks: string[] = []
  if (draft.images.length === 0) lacks.push("图片")
  if (!form.description.trim()) lacks.push("描述")
  if (!form.price.trim()) lacks.push("售价")
  if (form.postMode === "fixed" && !form.postPrice.trim()) lacks.push("邮费")
  if (!draft.category) lacks.push("分类")
  if (!form.address) lacks.push("发货地")
  return lacks
}
