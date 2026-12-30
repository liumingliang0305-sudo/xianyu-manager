import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { PlusIcon, SendIcon, Trash2Icon } from "lucide-react"
import { useEffect, useRef, useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { ItemThumb } from "@/features/items/item-bits"
import { orderKeys } from "@/features/orders/queries"
import { errorMessage, type Item, type Order } from "@/lib/api"
import { deliveryApi, type Material, type MaterialKind, type NewMaterial } from "@/lib/api/delivery"
import { shortTime } from "@/lib/format"

const labels = { code: "卡密", text: "文字", image: "图片" }
const kinds = Object.keys(labels) as MaterialKind[]

type Product = Item | Order
type Operation =
  | { type: "add"; input: NewMaterial }
  | { type: "remove"; id: number }
  | { type: "send"; id: number; order: Order }

function MaterialImage({ product, id, large }: { product: Product; id: number; large: boolean }) {
  const ref = useRef<HTMLImageElement>(null)
  const image = useQuery({
    queryKey: ["delivery-image", product.account_id, product.item_id, id],
    queryFn: () => deliveryApi(product.account_id, product.item_id).image(id),
    staleTime: Infinity,
    gcTime: 0,
  })
  useEffect(() => {
    if (!image.data || !ref.current) return
    const url = URL.createObjectURL(image.data)
    ref.current.src = url
    return () => URL.revokeObjectURL(url)
  }, [image.data])
  if (image.isError) return <span className="text-destructive">图片读取失败</span>
  if (!image.data) return <span className="text-muted-foreground">加载中…</span>
  return (
    <img
      ref={ref}
      alt="发货图片"
      className={
        large
          ? "max-h-[38svh] w-full rounded-md object-contain"
          : "size-14 shrink-0 rounded-md border object-cover"
      }
    />
  )
}

function Preview({ product, row, large = false }: { product: Product; row: Material; large?: boolean }) {
  if (row.kind === "image") return <MaterialImage product={product} id={row.id} large={large} />
  if (row.kind === "code")
    return (
      <span className="font-mono" translate="no">
        {row.preview} <span className="text-xs text-muted-foreground">#{row.id}</span>
      </span>
    )
  return (
    <p className={`whitespace-pre-wrap wrap-anywhere ${large ? "" : "line-clamp-3"}`}>{row.preview}</p>
  )
}

function AddForm({
  kind,
  busy,
  onSave,
  onCancel,
}: {
  kind: MaterialKind
  busy: boolean
  onSave: (input: NewMaterial) => void
  onCancel: () => void
}) {
  const [text, setText] = useState("")
  const [file, setFile] = useState<File>()
  const tooLarge = file && file.size > 20 * 1024 * 1024
  const count = text.split(/\r?\n/).filter((line) => line.trim()).length
  return (
    <>
      {kind === "image" ? (
        <div className="space-y-2">
          <Input
            type="file"
            accept="image/*"
            aria-label="选择发货图片"
            disabled={busy}
            onChange={(e) => setFile(e.currentTarget.files?.[0])}
          />
          {tooLarge && (
            <p role="alert" className="text-destructive">
              图片超过 20 MB，请换一张
            </p>
          )}
          <p className="text-xs text-muted-foreground">每次上传一张，最大 20 MB。图片可用于多笔订单。</p>
        </div>
      ) : (
        <div className="space-y-2">
          <Textarea
            value={text}
            aria-label={labels[kind]}
            autoComplete="off"
            spellCheck={false}
            disabled={busy}
            className="min-h-28 max-h-48"
            placeholder={
              kind === "code" ? "粘贴卡密，每行一条" : "输入发给买家的文字，例如使用步骤或下载链接"
            }
            onChange={(e) => setText(e.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            {kind === "code"
              ? `已填 ${count} / 200 条，每条只能发一次。保存后只显示编号和部分尾号。`
              : `${text.length} / 500 字，文字可用于多笔订单。一次性卡密请单独保存。`}
          </p>
        </div>
      )}
      <DialogFooter>
        <Button variant="outline" disabled={busy} onClick={onCancel}>
          取消
        </Button>
        <Button
          disabled={busy || (kind === "image" ? !file || tooLarge : !text.trim())}
          onClick={() => {
            if (kind !== "image") onSave({ kind, content: text })
            else if (file) onSave({ kind, file })
          }}
        >
          {busy ? "保存中…" : `保存${labels[kind]}`}
        </Button>
      </DialogFooter>
    </>
  )
}

export function DeliveryDialog({ product, onClose }: { product: Product; onClose: () => void }) {
  const order = "order_id" in product ? product : undefined
  const { account_id: account, item_id: item } = product
  const api = deliveryApi(account, item)
  const client = useQueryClient()
  const [tab, setTab] = useState<MaterialKind>()
  const [adding, setAdding] = useState(false)
  const [previewReady, setPreviewReady] = useState(false)
  const [selected, setSelected] = useState<number>()
  const library = useQuery({
    queryKey: ["delivery", account, item, order?.order_id],
    queryFn: () => api.list(order),
    gcTime: 0,
    refetchOnWindowFocus: true,
  })
  const rows = library.data?.materials ?? []
  const uncertain = rows.find((r) => r.created_at !== null && !r.sent)
  const kind = tab ?? uncertain?.kind ?? kinds.find((k) => rows.some((r) => r.kind === k)) ?? "code"
  const shown = rows.filter((r) => r.kind === kind)
  const available = shown.filter((r) => r.created_at === null)
  const chosen = available.find((r) => r.id === selected)
  const used = shown.length - available.length
  const limit = order && kind === "code" && used >= order.quantity
  const buyer = order && (order.peer_nick || order.peer_id || "买家信息缺失")
  const reset = () => {
    setAdding(false)
    setPreviewReady(false)
    setSelected(undefined)
    mutation.reset()
  }
  const mutation = useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: async (op: Operation) => {
      if (op.type === "add") return `已保存 ${(await api.add(op.input)).added} 条素材`
      if (op.type === "send") {
        await api.send(op.id, op.order)
        return "已发到买家聊天，请到闲鱼 App 确认发货"
      }
      await api.remove(op.id)
      return "已删除素材"
    },
    onSuccess: (message) => {
      toast.success(message)
    },
    onSettled: async (_data, error, op) => {
      if (op.type === "send") void client.invalidateQueries({ queryKey: orderKeys.list(account) })
      await client.invalidateQueries({ queryKey: ["delivery", account] })
      if (!error) {
        setAdding(false)
        setSelected(undefined)
      }
    },
  })
  const busy = mutation.isPending
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose()
      }}
    >
      <DialogContent
        className="grid-cols-[minmax(0,1fr)] border ring-0 sm:max-w-lg"
        showCloseButton={!busy}
      >
        <DialogHeader className="pr-7">
          <DialogTitle>{order ? "快捷发货" : "发货素材"}</DialogTitle>
          <DialogDescription className="flex items-center gap-3 pt-1" asChild>
            <div>
              <ItemThumb url={product.pic_url} />
              <div className="min-w-0">
                <p className="line-clamp-2 font-medium wrap-anywhere text-foreground">
                  {product.title || `商品 ${item}`}
                  {order && order.quantity > 1 && ` × ${order.quantity}`}
                </p>
                <p className="mt-0.5 text-xs wrap-anywhere">
                  {order ? `${buyer} · 订单 ${order.order_id}` : `商品 ${item}`}
                </p>
              </div>
            </div>
          </DialogDescription>
        </DialogHeader>
        {library.data && library.data.root !== item && (
          <p className="text-xs text-muted-foreground">
            与重新上架前的商品 {library.data.root} 共用素材和库存
          </p>
        )}
        {library.isPending && <p role="status">正在读取素材…</p>}
        {library.isError && (
          <div role="alert">
            {errorMessage(library.error)}
            <Button variant="link" onClick={() => void library.refetch()}>
              重试
            </Button>
          </div>
        )}
        {uncertain && (
          <p role="alert" className="text-sm">
            有{labels[uncertain.kind]}未收到发送回执，请先核对买家聊天记录。
          </p>
        )}
        {mutation.isError && (
          <p role="alert" className="text-destructive">
            {errorMessage(mutation.error)}
          </p>
        )}
        {library.data && !chosen && (
          <>
            <div className="flex items-center justify-between gap-1 border-b pb-1">
              <Tabs
                value={kind}
                onValueChange={(value) => {
                  reset()
                  setTab(value as MaterialKind)
                }}
              >
                <TabsList variant="line" aria-label="素材类型">
                  {kinds.map((k) => (
                    <TabsTrigger key={k} value={k} disabled={busy || adding}>
                      {labels[k]}
                      <span className="text-xs tabular-nums">
                        {rows.filter((r) => r.kind === k && r.created_at === null).length}
                      </span>
                    </TabsTrigger>
                  ))}
                </TabsList>
              </Tabs>
              {!adding && (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => {
                    reset()
                    setTab(kind)
                    setAdding(true)
                  }}
                >
                  <PlusIcon />
                  添加
                </Button>
              )}
            </div>
            {adding ? (
              <AddForm
                kind={kind}
                busy={busy}
                onCancel={reset}
                onSave={(input) => mutation.mutate({ type: "add", input })}
              />
            ) : (
              <>
                {shown.length === 0 ? (
                  <p className="py-6 text-center text-muted-foreground">
                    还没有{labels[kind]}，点「添加」备货
                  </p>
                ) : (
                  <ul className="max-h-[42svh] divide-y overflow-y-auto">
                    {shown.map((row) => (
                      <li key={row.id} className="flex items-center justify-between gap-3 py-2.5">
                        <div className="min-w-0">
                          <Preview row={row} product={product} />
                          {row.created_at !== null && (
                            <p className="mt-1 text-xs text-muted-foreground">
                              {shortTime(row.created_at)} ·{" "}
                              {row.sent ? "已发送" : "待核对，请查看聊天记录"}
                            </p>
                          )}
                        </div>
                        {row.created_at === null && (
                          <Button
                            size="sm"
                            variant={order ? "outline" : "ghost"}
                            disabled={busy || !!limit || !!(order && !order.peer_id)}
                            onClick={() => {
                              reset()
                              setTab(kind)
                              setSelected(row.id)
                            }}
                          >
                            {order ? (
                              "选用"
                            ) : (
                              <>
                                <Trash2Icon />
                                删除
                              </>
                            )}
                          </Button>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-[13px] leading-relaxed text-muted-foreground">
                  {order
                    ? !order.peer_id
                      ? "缺少买家信息，请先同步订单。"
                      : `${kind === "code" ? `本单已占用 ${used} / ${order.quantity} 条卡密。` : ""}这里只发聊天消息，发货请在闲鱼 App 确认。`
                    : "在「卖出的」待发货订单中选用。卡密只能发一次，文字和图片可以复用。"}
                </p>
              </>
            )}
          </>
        )}
        {chosen && (
          <>
            <div className="space-y-2">
              <h3 className="font-medium">
                {order ? `把这条${labels[kind]}发给 ${buyer}？` : `删除这条${labels[kind]}？`}
              </h3>
              <div
                className="max-h-[42svh] overflow-y-auto rounded-md border bg-muted/40 p-3"
                onLoadCapture={() => setPreviewReady(true)}
              >
                <Preview row={chosen} product={product} large />
              </div>
              <p className="text-[13px] leading-relaxed text-muted-foreground">
                {order
                  ? `${kind === "code" ? "将发送完整卡密并扣除 1 条库存。" : ""}发送到买家聊天后，还需在闲鱼 App 确认发货。`
                  : "删除后无法恢复。共用这份素材的商品也会同步移除该素材。"}
              </p>
            </div>
            <DialogFooter>
              <Button variant="outline" disabled={busy} onClick={reset}>
                返回
              </Button>
              {order ? (
                <Button
                  disabled={busy || !!limit || library.isError || (kind === "image" && !previewReady)}
                  onClick={() => mutation.mutate({ type: "send", id: chosen.id, order })}
                >
                  <SendIcon />
                  {busy ? "发送中…" : "确认发送"}
                </Button>
              ) : (
                <Button
                  variant="destructive"
                  disabled={busy}
                  onClick={() => mutation.mutate({ type: "remove", id: chosen.id })}
                >
                  {busy ? "删除中…" : "确认删除"}
                </Button>
              )}
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
