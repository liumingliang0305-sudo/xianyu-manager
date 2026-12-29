import { CopyIcon, DownloadIcon } from "lucide-react"
import { toast } from "sonner"

import { Callout } from "@/components/callout"
import { Button } from "@/components/ui/button"
import type { Draft } from "@/lib/api"
import { thumb } from "@/lib/format"
import { useDraftImage } from "./queries"

function SaveImage({ account, draft, index }: { account: string; draft: Draft; index: number }) {
  const image = draft.images[index]
  // 新草稿即使传过闲鱼，后台也保留了原图。编辑和重新上架的原图只在闲鱼上。
  const remote = image.url && (draft.edit_item_id || draft.relist_item_id)
  const local = useDraftImage(account, draft.id, remote ? undefined : image.sha)
  const url = local.data ?? (image.url ? thumb(image.url, 1200) : null)
  const label = `图片 ${index + 1}`
  if (!url) return <Button size="sm" disabled>{local.isError ? `${label} 读取失败` : `读取${label}…`}</Button>
  return (
    <Button variant="outline" size="sm" asChild>
      <a href={url} download={local.data ? `draft-${draft.id}-${index + 1}.jpg` : undefined}
        target="_blank" rel="noreferrer">
        <DownloadIcon />{local.data ? "下载" : "打开"}{label}
      </a>
    </Button>
  )
}

export function AppHandoff({ account, draft, description }: {
  account: string
  draft: Draft
  description: string
}) {
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(description)
      toast.success("已复制描述，可粘贴到闲鱼 App")
    } catch {
      toast.error("复制失败，请在描述框里手动复制")
    }
  }
  return (
    <Callout tone="warning" title="闲鱼暂不支持这件商品在网页端操作">
      <p>
        当前分类为「{draft.category ?? "未选择"}」。如果分类有误，请在上方重新推荐或选对分类。
        分类正确的话，请保存图片、复制描述，到闲鱼 App 里{draft.edit_item_id ? "编辑" : "发布"}。
      </p>
      <div className="mt-2 flex flex-wrap gap-2 text-foreground">
        <Button size="sm" disabled={!description.trim()} onClick={() => void copy()}>
          <CopyIcon />复制描述
        </Button>
        {draft.images.map((image, index) => (
          <SaveImage key={image.sha} account={account} draft={draft} index={index} />
        ))}
      </div>
    </Callout>
  )
}
