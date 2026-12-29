import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { useNavigate } from "react-router"
import { toast } from "sonner"

import { ImagePickerDialog } from "@/components/image-picker-dialog"
import { NativeSelect } from "@/components/native-select"
import { draftKeys } from "@/features/publish/queries"
import { useCurrentAccount } from "@/hooks/use-account"
import { api, errorMessage, type ImageLayout, type StashItem } from "@/lib/api"
import { thumb } from "@/lib/format"

export function StashDraftPicker({ item, urls, onClose }: {
  item: StashItem
  urls: string[]
  onClose: () => void
}) {
  const account = useCurrentAccount()
  const navigate = useNavigate()
  const client = useQueryClient()
  const [layout, setLayout] = useState<ImageLayout>("original")
  const create = useMutation({
    mutationFn: (images: string[]) => api.draftFromStash(account, item.item_id, images, layout),
    onSuccess: (draft) => {
      void client.invalidateQueries({ queryKey: draftKeys.list(account) })
      navigate(`/publish?draft=${draft.id}`)
    },
    onError: (error) => toast.error(errorMessage(error)),
  })

  return (
    <ImagePickerDialog
      title="选图做同款"
      description={
        <>
          请只使用有权使用的图文。草稿会带上{item.description ? "描述" : "标题"}和参考售价，核对后再发布。
          <label className="mt-3 flex items-center gap-2 text-foreground">
            图片版式
            <NativeSelect
              value={layout}
              disabled={create.isPending}
              onChange={(e) => setLayout(e.target.value as ImageLayout)}
            >
              <option value="original">原比例</option>
              <option value="square">方图 1:1 · 虚化背景</option>
              <option value="portrait">竖图 4:5 · 虚化背景</option>
            </NativeSelect>
          </label>
        </>
      }
      images={urls.map((url) => ({ key: url, sha: url }))}
      renderImage={(image, size) => (
        <img src={thumb(image.key, size * 2)} alt="" referrerPolicy="no-referrer"
          width={size} height={size} className="aspect-square rounded-md bg-muted object-contain" />
      )}
      confirmLabel="建同款草稿"
      pendingLabel="正在处理图片…"
      pending={create.isPending}
      onConfirm={(images) => create.mutate(images)}
      onClose={onClose}
    />
  )
}
