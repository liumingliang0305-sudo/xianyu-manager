import { ApiError, authorizedFetch } from "./client"
import { draftsPath } from "./paths"

export async function imageBlob(url: string): Promise<Blob> {
  let resp: Response
  try {
    resp = await authorizedFetch(url)
  } catch {
    throw new ApiError(0, "network", "连不上后台，图片读取失败")
  }
  if (!resp.ok) {
    const body = await resp.json().catch(() => null)
    throw new ApiError(resp.status, body?.code ?? "http_error", body?.message ?? "取图片失败")
  }
  return resp.blob()
}

/** 草稿里的一张图。要带访问令牌取，返回图片本身，页面上用 blob: 地址显示 */
export async function draftImage(account: string, draftId: number, sha: string): Promise<Blob> {
  return imageBlob(`/api${draftsPath(account)}/${draftId}/images/${sha}`)
}

/** 第三方货源的本地图片，先鉴权再读取，原站不可用时仍能查看。 */
export async function sourceImage(sourceId: string, sha: string): Promise<Blob> {
  return imageBlob(`/api/sources/${encodeURIComponent(sourceId)}/images/${sha}`)
}

/** 问题反馈里的一张截图，要带访问令牌取，页面上用 blob: 地址显示 */
export async function feedbackImage(feedbackId: number, sha: string): Promise<Blob> {
  return imageBlob(`/api/feedback/${feedbackId}/images/${sha}`)
}
