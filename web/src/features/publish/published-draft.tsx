import { ExternalLinkIcon, Trash2Icon } from "lucide-react"
import { useState, type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { type Draft } from "@/lib/api"
import { dateTime, itemUrl, yuan } from "@/lib/format"
import { DraftImage } from "./draft-image"
import { POST_OPTIONS } from "./draft-form"
import { DeleteDraftDialog } from "./draft-dialogs"

/** 已经发布的草稿：只看，不能改 */
export function PublishedDraft({
  account,
  draft,
  onDeleted,
}: {
  account: string
  draft: Draft
  onDeleted: () => void
}) {
  const [deleting, setDeleting] = useState(false)
  const rows: [string, ReactNode][] = [
    ["售价", yuan(draft.price_cent)],
    ["分类", draft.category ?? "-"],
    ["邮费", POST_OPTIONS.find((o) => o.value === draft.post_mode)?.label],
    ["发货地", draft.address?.poiName ?? "-"],
    ["发布时间", dateTime(draft.published_at)],
  ]
  return (
    <div className="flex flex-col gap-5 p-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm">
          已发布 · 商品 ID{" "}
          <span className="font-mono" translate="no">
            {draft.item_id}
          </span>
          {draft.relist_item_id && (
            <span className="text-muted-foreground">
              {" "}
              · 照{" "}
              <span className="font-mono" translate="no">
                {draft.relist_item_id}
              </span>{" "}
              重新上架
            </span>
          )}
        </p>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={() => setDeleting(true)}>
            <Trash2Icon />
            删除草稿记录
          </Button>
          <Button variant="outline" asChild>
            <a href={itemUrl(draft.item_id!)} target="_blank" rel="noreferrer">
              在闲鱼上看
              <ExternalLinkIcon />
            </a>
          </Button>
        </div>
      </div>
      <ul className="flex flex-wrap gap-2">
        {draft.images.map((img) => (
          <li key={img.sha}>
            <DraftImage
              account={account}
              draftId={draft.id}
              sha={img.sha}
              url={img.url}
              size={96}
              className="border"
            />
          </li>
        ))}
      </ul>
      <p className="text-sm whitespace-pre-wrap">{draft.description}</p>
      <dl className="grid grid-cols-[5rem_1fr] gap-x-4 gap-y-2 text-sm">
        {rows.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-muted-foreground">{name}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {deleting && (
        <DeleteDraftDialog
          account={account}
          draft={draft}
          onClose={() => setDeleting(false)}
          onDeleted={onDeleted}
        />
      )}
    </div>
  )
}
