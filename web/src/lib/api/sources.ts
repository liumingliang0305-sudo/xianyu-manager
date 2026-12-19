import { request } from "./client"
import type { Draft } from "./drafts"

export interface SourceSummary {
  source_id: string
  url: string
  title: string
  /** 哪个网站：简篇、秀米、自我游分销商城…… */
  platform: string
  host: string
  /** 用哪个解析方案取的 */
  parser: string
  parser_name: string
  author: string
  preview: string
  content_length: number
  cover_sha: string | null
  image_count: number
  missing_images: number
  imported_at: number
  updated_at: number
}

export interface SourceImage {
  url: string
  sha: string | null
  width: number | null
  height: number | null
}

export interface ThirdPartySource extends SourceSummary {
  content: string
  images: SourceImage[]
}

/** 第三方货源的解析方案：auto 之外可以手动选的 */
export interface SourceParser {
  id: string
  name: string
  /** 适用的网站 */
  sites: string
  /** 怎么取的 */
  summary: string
}

/** 粘贴链接后的识别结果：哪个网站、什么链接、该用哪个解析方案 */
export interface SourceDetection {
  input_url: string
  /** 识别用的地址：短链接跳转后的 */
  url: string
  host: string
  site: string
  /** 链接是什么，如「秀米图文作品」「商城商品页（商品号 1）」 */
  link: string
  parser: string
  /** url 按网址；redirect 短链接跳转后按网址；page 按网页特征；fallback 没认出，按普通网页 */
  matched_by: "url" | "redirect" | "page" | "fallback"
  reason: string
}

export const sourcesApi = {
  sources: () => request<{ sources: SourceSummary[] }>("/sources").then((r) => r.sources),

  source: (sourceId: string) => request<ThirdPartySource>(`/sources/${encodeURIComponent(sourceId)}`),

  sourceParsers: () =>
    request<{ parsers: SourceParser[] }>("/sources/parsers").then((r) => r.parsers),

  detectSource: (url: string) =>
    request<SourceDetection>("/sources/detect", { method: "POST", body: JSON.stringify({ url }) }),

  /** parser 为 auto 时后台按识别结果选方案 */
  importSource: ({ url, parser }: { url: string; parser: string }) =>
    request<{ source: ThirdPartySource; added: boolean }>("/sources", {
      method: "POST", body: JSON.stringify({ url, parser }),
    }),

  fetchSourceImages: (sourceId: string) =>
    request<ThirdPartySource>(`/sources/${encodeURIComponent(sourceId)}/images`, { method: "POST" }),

  deleteSource: (sourceId: string) =>
    request<{ ok: true }>(`/sources/${encodeURIComponent(sourceId)}`, { method: "DELETE" }),

  /** 照第三方货源建发布草稿。images 是挑的图（sha，按顺序，1–9 张）；不传是下载下来的前 9 张 */
  draftFromSource: (account: string, sourceId: string, images?: string[]) =>
    request<Draft>(
      `/accounts/${encodeURIComponent(account)}/sources/${encodeURIComponent(sourceId)}/draft`,
      { method: "POST", body: images ? JSON.stringify({ images }) : undefined },
    ),
}
