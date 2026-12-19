import { type Draft } from "@/lib/api"
import { PublishedDraft } from "./published-draft"
import { EditableDraft } from "./editable-draft"

/**
 * 一个草稿的表单。发新商品和编辑已有商品（draft.edit_item_id）用的是同一个表单，
 * 编辑时"发布"换成"保存到闲鱼"，"删除草稿"换成"放弃改动"。
 * `onPublished`：发布（提交改动）成功以后。
 */
export function DraftEditor({
  account,
  draft,
  onDeleted,
  onPublished,
}: {
  account: string
  draft: Draft
  onDeleted: () => void
  onPublished?: (draft: Draft) => void
}) {
  if (draft.item_id) return <PublishedDraft account={account} draft={draft} onDeleted={onDeleted} />
  return (
    <EditableDraft account={account} draft={draft} onDeleted={onDeleted} onPublished={onPublished} />
  )
}
