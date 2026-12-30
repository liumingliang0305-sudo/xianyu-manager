import { Loader2Icon, RefreshCwIcon } from "lucide-react"
import { useMemo, useState } from "react"
import { useNavigate } from "react-router"
import { toast } from "sonner"

import { CountFilter } from "@/components/count-filter"
import { PageHeader, Section } from "@/components/page-header"
import { EmptyState, LoadError, RowsSkeleton, SearchInput } from "@/components/states"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { AutoSyncButton } from "@/features/autosync/auto-sync-dialog"
import { useAutoSyncVisit, useSyncJob, useSyncStream } from "@/features/autosync/queries"
import { DeliveryDialog } from "@/features/delivery/delivery-dialog"
import { useCurrentAccount } from "@/hooks/use-account"
import { useUrlParam } from "@/hooks/use-url-param"
import { ApiError, errorMessage, type Item } from "@/lib/api"
import { itemState, timeAgo, type ItemState } from "@/lib/format"

import { ConfirmItemDialog } from "./confirm-dialog"
import { ItemDetailSheet } from "./item-detail-sheet"
import { ItemsTable, type ItemActionKind } from "./items-table"
import { OpsList } from "./ops-list"
// 浏览、收藏的刷新单独放在 stats-*，和这页别的操作分开
import { StatsBar } from "./stats-bar"
import { useStatsRefresh } from "./stats-refresh"
import { PriceDialog } from "./price-dialog"
import { useItemOps, useItems, useRelist, useSyncItems } from "./queries"

type Tab = ItemState | "all"

const TABS: { value: Tab; label: string }[] = [
  { value: "online", label: "在售" },
  { value: "sold", label: "已卖出" },
  { value: "gone", label: "不在主页" },
  { value: "all", label: "全部" },
]

/**
 * 同步只翻主页上的商品列表。浏览、收藏不在列表里：以前同步时逐个调买家看的商品详情接口来补，
 * 那个接口从后台调会被闲鱼要求验证，现在由浏览器插件在 Chrome 里拿（列表上面的 StatsBar，自动、手动都在那）。
 * `running`：后台正在同步商品（自动的、或者别的页面点的），按钮先不让点
 */
function SyncControls({
  account,
  hasItems,
  running,
}: {
  account: string
  hasItems: boolean
  running: boolean
}) {
  const sync = useSyncItems(account)
  const busy = sync.isPending || running

  const run = () =>
    sync.mutate(undefined, {
      onSuccess: (r) =>
        toast.success(
          `同步完成：新增 ${r.added.length}，更新 ${r.updated.length}，不在主页 ${r.gone.length}`,
        ),
      onError: (error) => toast.error(errorMessage(error)),
    })

  return (
    <Button onClick={run} disabled={busy} variant={hasItems ? "outline" : "default"}>
      {busy ? <Loader2Icon className="animate-spin" /> : <RefreshCwIcon />}
      {busy ? "同步中…" : "从闲鱼同步"}
    </Button>
  )
}

export function ItemsPage() {
  const account = useCurrentAccount()
  useSyncStream(account, ["items"])
  useAutoSyncVisit(account, ["items"])
  const syncing = useSyncJob(account, "items")?.running ?? false
  const items = useItems(account)
  // 正在拿浏览、收藏的那一件，表格里那一格转圈
  const stats = useStatsRefresh()
  const statsLoading = stats.account === account ? stats.current : null
  const ops = useItemOps(account)
  const [tab, setTab] = useUrlParam<Tab>("status", "online", TABS.map((t) => t.value))
  const [search, setSearch] = useState("")
  const [action, setAction] = useState<{ kind: ItemActionKind; item: Item } | null>(null)
  const navigate = useNavigate()
  const relist = useRelist(account)
  // 编辑后上架：先抄成草稿（可能要请求一次闲鱼），再去发布页打开它，改好了在那里发
  const editRelist = (item: Item) => {
    if (relist.isPending) return
    const loading = toast.loading("正在照原商品建草稿…")
    relist.mutate(
      { itemId: item.item_id, publish: false },
      {
        onSuccess: (draft) => navigate(`/publish?draft=${draft.id}`),
        onError: (error) => toast.error(`建草稿失败：${errorMessage(error)}`),
        onSettled: () => toast.dismiss(loading),
      },
    )
  }
  // 重新上架：照原样直接发一个新商品。发不出去时草稿留在发布页，可以去改了再发。
  // 闲鱼说网页端发不了的（图书这类分类）改了也发不了，不给"编辑后上架"
  const relistNow = (item: Item) => {
    if (relist.isPending) return
    relist.mutate(
      { itemId: item.item_id, publish: true },
      {
        onSuccess: (draft) => toast.success(`已重新上架，新商品 ID ${draft.item_id}`),
        onError: (error) => {
          const message = `重新上架失败：${errorMessage(error)}`
          if (error instanceof ApiError && error.code === "web_unsupported") toast.error(message)
          else
            toast.error(message, {
              action: { label: "编辑后上架", onClick: () => editRelist(item) },
            })
        },
      },
    )
  }
  const onAction = (kind: ItemActionKind, item: Item) => {
    if (kind === "edit") navigate(`/items/${item.item_id}/edit`)
    else if (kind === "relist") relistNow(item)
    else if (kind === "relist-edit") editRelist(item)
    else setAction({ kind, item })
  }
  const relisting = relist.isPending && relist.variables.publish ? relist.variables.itemId : null

  const all = useMemo(() => items.data?.items ?? [], [items.data])
  const byState = useMemo(() => {
    const groups: Record<ItemState, Item[]> = { online: [], sold: [], gone: [] }
    for (const item of all) groups[itemState(item)].push(item)
    return groups
  }, [all])
  const titles = useMemo(() => new Map(all.map((it) => [it.item_id, it.title])), [all])

  const query = search.trim().toLowerCase()
  const inTab = tab === "all" ? all : byState[tab]
  const visible = inTab.filter(
    (it) => !query || it.title.toLowerCase().includes(query) || it.item_id.includes(query),
  )
  const close = () => setAction(null)
  // 详情抽屉开着的时候列表可能换了（刷新了浏览/收藏、同步完了），给它列表里现在的这一件
  const opened =
    action?.kind === "detail"
      ? (all.find((it) => it.item_id === action.item.item_id) ?? action.item)
      : null

  let body
  if (items.isPending) body = <RowsSkeleton height="h-14" />
  else if (items.isError)
    body = <LoadError what="读取本地商品" error={items.error} onRetry={() => void items.refetch()} />
  else if (all.length === 0)
    body = syncing ? (
      <EmptyState title="正在从闲鱼同步商品…">同步完列表会自己出来</EmptyState>
    ) : (
      <EmptyState title="本地还没有商品">
        点右上角「从闲鱼同步」，把主页上的商品拉下来
      </EmptyState>
    )
  else if (visible.length === 0)
    body = (
      <EmptyState>
        {query ? `「${search.trim()}」没有匹配的商品` : `没有${TABS.find((t) => t.value === tab)?.label}的商品`}
      </EmptyState>
    )
  else
    body = (
      <ItemsTable
        items={visible}
        onAction={onAction}
        relisting={relisting}
        statsLoading={statsLoading}
      />
    )

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="商品"
        description={`主页上的商品 · 上次同步 ${items.isPending ? "…" : timeAgo(items.data?.last_synced_at)}`}
        actions={
          <>
            <AutoSyncButton account={account} job="items" />
            <SyncControls account={account} hasItems={all.length > 0} running={syncing} />
          </>
        }
      />

      <div className="flex flex-col gap-3">
        <CountFilter
          label="商品状态"
          value={tab}
          onChange={setTab}
          options={TABS.map(({ value, label }) => ({
            value,
            label,
            count: items.isPending ? null : value === "all" ? all.length : byState[value].length,
          }))}
        />
        <Card className="gap-0 py-0">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-3">
            <SearchInput
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜标题或商品 ID…"
              aria-label="搜索商品"
              className="w-full sm:w-64"
            />
            {query && inTab.length > 0 && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {visible.length} / {inTab.length} 件
              </span>
            )}
            <StatsBar account={account} items={items.data?.items} syncing={syncing} />
          </div>
          {body}
        </Card>
      </div>

      <Section title="最近的改动" aside="通过本系统做的，成功失败都记">
        {!ops.data ? (
          <Skeleton className="h-16 w-full" />
        ) : ops.data.length === 0 ? (
          <OpsList ops={[]} />
        ) : (
          <Card className="py-0">
            <div className="px-4">
              <OpsList ops={ops.data.slice(0, 20)} titles={titles} />
            </div>
          </Card>
        )}
      </Section>

      {opened && <ItemDetailSheet account={account} item={opened} onClose={close} />}
      {action?.kind === "delivery" && action.item.account_id === account && (
        <DeliveryDialog product={action.item} onClose={close} />
      )}
      {action?.kind === "price" && (
        <PriceDialog account={account} item={action.item} onClose={close} />
      )}
      {(action?.kind === "downshelf" || action?.kind === "delete") && (
        <ConfirmItemDialog account={account} item={action.item} kind={action.kind} onClose={close} />
      )}
    </div>
  )
}
