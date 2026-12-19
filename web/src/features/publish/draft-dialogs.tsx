import { Loader2Icon } from "lucide-react"
import { toast } from "sonner"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { errorMessage, type Draft } from "@/lib/api"
import { useDeleteDraft } from "./queries"

export function DeleteDraftDialog({
  account,
  draft,
  onClose,
  onDeleted,
}: {
  account: string
  draft: Draft
  onClose: () => void
  onDeleted: () => void
}) {
  const remove = useDeleteDraft(account)
  const editing = draft.edit_item_id != null
  let description = "草稿和它的图片会从后台服务器上删掉，不能恢复。"
  if (editing) description = "暂存的改动和新加的图片都会删掉，闲鱼上的商品不受影响。下次编辑重新从闲鱼拉。"
  else if (draft.item_id) description = "只删本地的草稿记录和图片，已经发到闲鱼的商品不受影响。"
  return (
    <AlertDialog open onOpenChange={(open) => !open && !remove.isPending && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{editing ? "放弃这些改动？" : "删除这个草稿？"}</AlertDialogTitle>
          <AlertDialogDescription>{description}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>取消</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={remove.isPending}
            onClick={(e) => {
              e.preventDefault()
              remove.mutate(draft, {
                onSuccess: () => {
                  toast.success(editing ? "已放弃改动" : "草稿已删除")
                  onDeleted()
                },
                onError: (error) => toast.error(errorMessage(error)),
              })
            }}
          >
            {remove.isPending && <Loader2Icon className="animate-spin" />}
            {editing ? "放弃改动" : "删除"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
