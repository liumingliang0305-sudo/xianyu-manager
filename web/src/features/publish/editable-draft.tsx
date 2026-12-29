import { useQueryClient } from "@tanstack/react-query"
import {
  ImagePlusIcon,
  Loader2Icon,
  SaveIcon,
  SendIcon,
  SparklesIcon,
  Trash2Icon,
  Undo2Icon,
} from "lucide-react"
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react"
import { toast } from "sonner"
import { Callout } from "@/components/callout"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { api, ApiError, errorMessage, type Draft } from "@/lib/api"
import { countChars, timeAgo } from "@/lib/format"
import { cn } from "@/lib/utils"
import { LimitTextarea } from "./limit-textarea"
import {
  putDraft,
  useAddImage,
  useCheckWords,
  useChooseLabel,
  usePublish,
  useRecommend,
  useRemoveImage,
  useSaveDraft,
} from "./queries"
import { WordCheck, type PlatformState } from "./word-check"
import {
  MAX_IMAGES,
  MAX_DESC,
  SAVE_DELAY_MS,
  WORDS_DELAY_MS,
  ACCEPT,
  stripEmoji,
  POST_OPTIONS,
  KEEP_POST,
  type FormState,
  fromDraft,
  priceErrors,
  toPayload,
  missing,
} from "./draft-form"
import { Field, FieldError, Chip, ImageTile, PropertyRow } from "./draft-fields"
import { AddressPicker } from "./draft-address-picker"
import { DeleteDraftDialog } from "./draft-dialogs"
import { AppHandoff } from "./app-handoff"
import { PriceGuardDialog } from "./price-guard-dialog"

/** 正在编辑的草稿。表单停手 0.8 秒自动保存；推荐分类、发布前先把没保存的存掉。 */
export function EditableDraft({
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
  const client = useQueryClient()
  const [form, setForm] = useState(() => fromDraft(draft))
  const [dirty, setDirty] = useState(() => stripEmoji(draft.description) !== draft.description)
  const [deleting, setDeleting] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [guard, setGuard] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const editing = draft.edit_item_id != null
  const relisting = draft.relist_item_id != null

  const save = useSaveDraft(account, draft.id)
  const addImage = useAddImage(account, draft.id)
  const removeImage = useRemoveImage(account, draft.id)
  const recommend = useRecommend(account, draft.id)
  const choose = useChooseLabel(account, draft.id)
  const publish = usePublish(account, draft)
  const checkWords = useCheckWords(account, draft.id)
  // 平台检查没跑的原因，只对当时那段描述有效
  const [skipped, setSkipped] = useState<{ description: string; reason: string } | null>(null)

  const errors = priceErrors(form)
  const invalid = Object.keys(errors).length > 0
  // 描述超出字数照样自动保存，只是不让发
  const descCount = countChars(form.description, MAX_DESC).count
  const descOver = Math.max(descCount - MAX_DESC, 0)
  const order = draft.images.map((img) => img.sha)

  // 事件和定时器里用的最新表单。切到别的草稿（组件卸掉）时还有没保存的，直接存
  const latest = useRef({ form, dirty, invalid, order })
  useLayoutEffect(() => {
    latest.current = { form, dirty, invalid, order }
  })
  useEffect(
    () => () => {
      const { form, dirty, invalid, order } = latest.current
      if (!dirty || invalid) return
      void api
        .updateDraft(account, draft.id, toPayload(form, order))
        .then((saved) => putDraft(client, account, saved))
    },
    [account, draft.id, client],
  )

  const saveDraft = save.mutateAsync
  const flush = useCallback(async () => {
    const { form, dirty, invalid, order } = latest.current
    if (!dirty) return
    if (invalid) throw new Error("价格格式不对，改好再继续")
    // 马上记下已经在存了，免得自动保存和点按钮同时存两遍
    latest.current.dirty = false
    setDirty(false)
    try {
      await saveDraft(toPayload(form, order))
    } catch (error) {
      setDirty(true)
      throw error
    }
  }, [saveDraft])

  // 表单一变就重新计时
  useEffect(() => {
    if (!dirty || invalid) return
    const timer = setTimeout(() => {
      flush().catch((error) => toast.error(`保存失败：${errorMessage(error)}`))
    }, SAVE_DELAY_MS)
    return () => clearTimeout(timer)
  }, [form, dirty, invalid, flush])

  // 描述保存好了、还没按它查过平台，停一会儿再查。查完（或者没跑）needed 不变就不会再触发
  const wordsNeeded = draft.platform_words.needed
  const savedDescription = draft.description
  const runCheckWords = checkWords.mutate
  const checkNow = useCallback(
    (force: boolean) =>
      runCheckWords(force, {
        onSuccess: ({ skipped }) =>
          setSkipped(skipped ? { description: savedDescription, reason: skipped } : null),
      }),
    [runCheckWords, savedDescription],
  )
  const publishing = publish.isPending
  useEffect(() => {
    if (!wordsNeeded || dirty || publishing) return
    const timer = setTimeout(() => checkNow(false), WORDS_DELAY_MS)
    return () => clearTimeout(timer)
  }, [wordsNeeded, dirty, publishing, checkNow])

  const update = (patch: Partial<FormState>) => {
    setForm((f) => ({ ...f, ...patch }))
    setDirty(true)
  }

  const addFiles = async (files: File[]) => {
    const room = MAX_IMAGES - draft.images.length
    if (files.length > room) toast.error(`最多 ${MAX_IMAGES} 张，多出来的 ${files.length - room} 张没加`)
    for (const file of files.slice(0, Math.max(room, 0))) {
      try {
        await addImage.mutateAsync(file)
      } catch (error) {
        toast.error(`${file.name}：${errorMessage(error)}`)
      }
    }
  }

  const move = (from: number, to: number) => {
    if (invalid) {
      toast.error("价格格式不对，改好再调图片顺序")
      return
    }
    const next = [...order]
    const [sha] = next.splice(from, 1)
    next.splice(to, 0, sha)
    setDirty(false)
    save.mutate(toPayload(form, next), {
      onError: (error) => {
        setDirty(true)
        toast.error(errorMessage(error))
      },
    })
  }

  const runRecommend = async () => {
    try {
      await flush()
      await recommend.mutateAsync()
    } catch (error) {
      toast.error(errorMessage(error))
    }
  }

  const runPublish = async (force = false) => {
    setGuard(null)
    if (descOver > 0) {
      toast.error(`描述超出 ${descOver} 字，删掉标红的部分再${editing ? "保存到闲鱼" : "发布"}`)
      return
    }
    try {
      await flush()
      const done = await publish.mutateAsync(force)
      // 先把未保存标记清掉，跳走时卸载不会再存一遍
      latest.current.dirty = false
      toast.success(editing ? "已保存到闲鱼" : `已发布到闲鱼，商品 ID ${done.item_id}`)
      onPublished?.(done)
    } catch (error) {
      if (error instanceof ApiError && error.code === "price_guard") setGuard(error.message)
      else toast.error(`${editing ? "保存到闲鱼" : "发布"}失败：${errorMessage(error)}`)
    }
  }

  const lacks = missing(draft, form)
  const appOnly = draft.web_unsupported || draft.unsupported.length > 0
  // 发布按钮旁边说为什么还不能点
  const blockers = [
    ...(lacks.length ? [`还差：${lacks.join("、")}`] : []),
    ...(descOver > 0 ? [`描述超出 ${descOver} 字`] : []),
  ]
  const busy = publish.isPending
  const descDirty = form.description !== draft.description
  let platformState: PlatformState = { kind: "idle" }
  if (descDirty) platformState = { kind: "typing" }
  else if (checkWords.isPending) platformState = { kind: "checking" }
  else if (checkWords.isError) platformState = { kind: "failed", error: errorMessage(checkWords.error) }
  else if (skipped && skipped.description === draft.description)
    platformState = { kind: "skipped", reason: skipped.reason }
  else if (draft.platform_words.needed) platformState = { kind: "waiting" }
  const labelBusy = recommend.isPending || choose.isPending || busy

  // 编辑时自动保存只是暂存在后台，点"保存到闲鱼"才改到闲鱼上，用词上分开
  const saveWord = editing ? "暂存" : "保存"
  let saveState: string
  if (save.isPending) saveState = `${saveWord}中…`
  else if (invalid) saveState = `价格格式不对，没${saveWord}`
  else if (dirty) saveState = `有改动，马上${saveWord}`
  else saveState = `已${saveWord} · ${timeAgo(draft.updated_at)}`
  const postOptions = draft.post_keep ? [...POST_OPTIONS, KEEP_POST] : POST_OPTIONS

  return (
    <div className="flex flex-col">
      {relisting && (
        <p className="mx-6 mt-6 rounded-lg bg-muted/60 px-3 py-2.5 text-[13px] leading-relaxed text-muted-foreground">
          照商品{" "}
          <span className="font-mono text-foreground" translate="no">
            {draft.relist_item_id}
          </span>{" "}
          抄的，用来重新上架。发布后是一个新商品：商品 ID 是新的，想要、浏览从零算，原来的商品不动。
          原来的图已经在闲鱼上，不用重传。
        </p>
      )}
      <div className="divide-y divide-rule px-6 pt-6">
        <Field
          label="图片"
          required
          hintId="draft-images-hint"
          hint={`1–9 张，第一张是首图，可以直接拖进来。${editing || relisting ? "新加的图" : "图片"}存在后台服务器上，点${editing ? "保存" : "发布"}时才传到闲鱼；图片里不能有二维码`}
        >
          <ul
            aria-describedby="draft-images-hint"
            className={cn(
              "flex flex-wrap gap-2 rounded-lg transition-colors",
              dragging && "bg-muted outline-2 outline-dashed outline-border",
            )}
            onDragOver={(e) => {
              if (!e.dataTransfer.types.includes("Files")) return
              e.preventDefault()
              setDragging(true)
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault()
              setDragging(false)
              void addFiles([...e.dataTransfer.files].filter((f) => f.type.startsWith("image/")))
            }}
          >
            {draft.images.map((img, i) => (
              <ImageTile
                key={img.sha}
                account={account}
                draftId={draft.id}
                sha={img.sha}
                url={img.url}
                index={i}
                total={draft.images.length}
                busy={save.isPending || removeImage.isPending || busy}
                onMove={(to) => move(i, to)}
                onRemove={() =>
                  removeImage.mutate(img.sha, { onError: (e) => toast.error(errorMessage(e)) })
                }
              />
            ))}
            {draft.images.length < MAX_IMAGES && (
              <li>
                <button
                  type="button"
                  onClick={() => fileInput.current?.click()}
                  disabled={addImage.isPending || busy}
                  className="flex size-24 flex-col items-center justify-center gap-1 rounded-md border border-dashed border-input text-xs text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50"
                >
                  {addImage.isPending ? (
                    <Loader2Icon className="size-5 animate-spin" />
                  ) : (
                    <ImagePlusIcon className="size-5" />
                  )}
                  {addImage.isPending ? "上传中…" : draft.images.length ? "加图片" : "加首图"}
                </button>
                <input
                  ref={fileInput}
                  type="file"
                  accept={ACCEPT}
                  multiple
                  hidden
                  onChange={(e) => {
                    const files = [...(e.target.files ?? [])]
                    e.target.value = ""
                    void addFiles(files)
                  }}
                />
              </li>
            )}
          </ul>
        </Field>

        <Field
          label="描述"
          htmlFor="draft-desc"
          required
          hintId="draft-desc-hint"
          hint={`标题由闲鱼从描述里截。写清楚品牌型号、成色、来源；最多 ${MAX_DESC} 字，超出的标红，删掉才能${editing ? "保存" : "发布"}。输入或粘贴的 emoji 会自动去除`}
        >
          <div className="relative">
            <LimitTextarea
              id="draft-desc"
              value={form.description}
              limit={MAX_DESC}
              rows={6}
              disabled={busy}
              placeholder="描述一下宝贝的品牌型号、货品来源…"
              aria-invalid={descOver > 0 || undefined}
              aria-describedby="draft-desc-hint draft-desc-count"
              onChange={(e) => update({ description: stripEmoji(e.target.value) })}
              className="min-h-36 resize-y pb-6"
            />
            <span
              id="draft-desc-count"
              className={cn(
                "pointer-events-none absolute right-2.5 bottom-1.5 text-xs tabular-nums",
                descOver > 0 ? "font-medium text-destructive" : "text-muted-foreground",
              )}
            >
              {descOver > 0 && `超出 ${descOver} 字 · `}
              {descCount}/{MAX_DESC}
            </span>
          </div>
          <WordCheck draft={draft} state={platformState} onRecheck={() => checkNow(true)} />
        </Field>

        <Field
          label="分类和属性"
          required
          hint={
            draft.properties.length
              ? "闲鱼按描述推荐的，平台预先选了一项。改了哪一项，闲鱼会按新的选择刷新别的属性；改了描述可以重新推荐"
              : editing || relisting
                ? `${editing ? "商品现在" : "原来商品"}的分类和属性。想换的话点「重新推荐」，闲鱼按描述和现在的选择给出可选的`
                : "写好描述后点「推荐分类」，闲鱼按描述推荐分类和品牌、成色这些属性"
          }
        >
          <div className="flex items-center gap-3">
            <Button
              variant="outline"
              size="sm"
              disabled={!form.description.trim() || labelBusy || invalid}
              onClick={() => void runRecommend()}
            >
              {recommend.isPending ? <Loader2Icon className="animate-spin" /> : <SparklesIcon />}
              {draft.properties.length || editing || relisting ? "重新推荐" : "推荐分类"}
            </Button>
            {draft.category && (
              <span className="text-sm">
                分类：<span className="font-medium">{draft.category}</span>
              </span>
            )}
            {choose.isPending && <Loader2Icon className="size-4 animate-spin text-muted-foreground" />}
          </div>
          {draft.unsupported.length > 0 && (
            <Callout tone="warning" title={`这个分类网页端不支持${editing ? "编辑" : "发布"}`}>
              <p>
                要填{draft.unsupported.join("、")}。请核对分类，或在闲鱼 App 里操作。
              </p>
            </Callout>
          )}
          {draft.properties.length === 0 && draft.labels.length > 0 && (
            <dl className="flex flex-col gap-2 rounded-lg border p-3 text-[13px]">
              {draft.labels.map((label) => (
                <div key={label.name} className="grid grid-cols-[6.5rem_1fr] gap-3">
                  <dt className="text-muted-foreground">{label.name}</dt>
                  <dd>{label.value}</dd>
                </div>
              ))}
            </dl>
          )}
          {draft.properties.length > 0 && (
            <div className="flex flex-col gap-3 rounded-lg border p-3">
              {draft.properties.map((p) => (
                <PropertyRow
                  key={p.id}
                  property={p}
                  busy={labelBusy}
                  onChoose={(keys) =>
                    choose.mutate(
                      { propertyId: p.id, keys },
                      { onError: (e) => toast.error(errorMessage(e)) },
                    )
                  }
                />
              ))}
            </div>
          )}
        </Field>

        <Field label="价格" required>
          <div className="flex flex-wrap gap-4">
            <div className="flex w-40 flex-col gap-1.5">
              <Label htmlFor="draft-price" className="text-xs font-normal text-muted-foreground">
                售价（元）
              </Label>
              <Input
                id="draft-price"
                inputMode="decimal"
                autoComplete="off"
                value={form.price}
                disabled={busy}
                placeholder="比如 49…"
                aria-invalid={!!errors.price || undefined}
                aria-describedby={errors.price ? "draft-price-error" : undefined}
                onChange={(e) => update({ price: e.target.value })}
                className="tabular-nums"
              />
              <FieldError id="draft-price-error">{errors.price}</FieldError>
            </div>
            <div className="flex w-40 flex-col gap-1.5">
              <Label htmlFor="draft-orig" className="text-xs font-normal text-muted-foreground">
                原价（元，选填）
              </Label>
              <Input
                id="draft-orig"
                inputMode="decimal"
                autoComplete="off"
                value={form.origPrice}
                disabled={busy}
                placeholder="买的时候多少钱…"
                aria-invalid={!!errors.origPrice || undefined}
                aria-describedby={errors.origPrice ? "draft-orig-error" : undefined}
                onChange={(e) => update({ origPrice: e.target.value })}
                className="tabular-nums"
              />
              <FieldError id="draft-orig-error">{errors.origPrice}</FieldError>
            </div>
          </div>
        </Field>

        <Field
          label="邮费"
          hint={
            draft.post_keep
              ? "商品原来用的是 App 里设的运费模板，网页端改不了模板；选「沿用原来的」就照原样"
              : undefined
          }
        >
          <div className="flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="邮费">
            {postOptions.map((o) => (
              <Chip
                key={o.value}
                role="radio"
                selected={form.postMode === o.value}
                disabled={busy}
                onClick={() => update({ postMode: o.value })}
              >
                {o.label}
              </Chip>
            ))}
            <div className="ml-4 flex items-center gap-2">
              <Switch
                id="draft-take-self"
                checked={form.takeSelf}
                disabled={busy}
                onCheckedChange={(takeSelf) => update({ takeSelf })}
              />
              <Label htmlFor="draft-take-self" className="font-normal">
                支持自提
              </Label>
            </div>
          </div>
          {form.postMode === "fixed" && (
            <div className="flex w-40 flex-col gap-1.5">
              <Label htmlFor="draft-post" className="text-xs font-normal text-muted-foreground">
                邮费（元）
              </Label>
              <Input
                id="draft-post"
                inputMode="decimal"
                autoComplete="off"
                value={form.postPrice}
                disabled={busy}
                placeholder="比如 8…"
                aria-invalid={!!errors.postPrice || undefined}
                aria-describedby={errors.postPrice ? "draft-post-error" : undefined}
                onChange={(e) => update({ postPrice: e.target.value })}
                className="tabular-nums"
              />
              <FieldError id="draft-post-error">{errors.postPrice}</FieldError>
            </div>
          )}
        </Field>

        <Field
          label="发货地"
          htmlFor="draft-address"
          required
          hint={
            editing || relisting
              ? "可以按名字搜，也可以从闲鱼账号的常用地址里选"
              : "可以按名字搜，也可以从闲鱼账号的常用地址里选。新草稿会沿用上一个草稿选的"
          }
        >
          <AddressPicker
            account={account}
            value={form.address}
            disabled={busy}
            onChange={(address) => update({ address })}
          />
        </Field>
      </div>

      <div className="flex flex-col gap-3 border-t px-6 py-4">
        {appOnly ? (
          <AppHandoff account={account} draft={draft} description={form.description} />
        ) : draft.error && (
          <Callout tone="negative" title={editing ? "上次保存到闲鱼失败" : "上次发布失败"}>
            <p>{draft.error}</p>
          </Callout>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs text-muted-foreground" aria-live="polite">
            {saveState}
          </span>
          <div className="flex-1" />
          {blockers.length > 0 && (
            <span className="text-xs text-muted-foreground">{blockers.join("；")}</span>
          )}
          <Button variant="ghost" onClick={() => setDeleting(true)} disabled={busy}>
            {editing ? <Undo2Icon /> : <Trash2Icon />}
            {editing ? "放弃改动" : "删除草稿"}
          </Button>
          <Button
            onClick={() => void runPublish()}
            disabled={
              labelBusy || save.isPending || addImage.isPending || removeImage.isPending ||
              lacks.length > 0 || invalid || descOver > 0 || appOnly
            }
          >
            {busy ? <Loader2Icon className="animate-spin" /> : editing ? <SaveIcon /> : <SendIcon />}
            {appOnly ? "请在闲鱼 App 操作" : editing ? (busy ? "保存中…" : "保存到闲鱼") : busy ? "发布中…" : "发布到闲鱼"}
          </Button>
        </div>
      </div>

      {deleting && (
        <DeleteDraftDialog
          account={account}
          draft={draft}
          onClose={() => setDeleting(false)}
          onDeleted={() => {
            setDirty(false)
            latest.current.dirty = false
            onDeleted()
          }}
        />
      )}
      {guard && (
        <PriceGuardDialog
          message={guard}
          onConfirm={() => void runPublish(true)}
          onClose={() => setGuard(null)}
        />
      )}
    </div>
  )
}
