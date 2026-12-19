import { ArrowLeftIcon, ArrowRightIcon, XIcon } from "lucide-react"
import { type ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { type DraftProperty } from "@/lib/api"
import { cn } from "@/lib/utils"
import { DraftImage } from "./draft-image"

/** 表单里的一块：左边名字，右边内容和提示 */
export function Field({
  label,
  htmlFor,
  required,
  hint,
  hintId,
  children,
}: {
  label: string
  htmlFor?: string
  required?: boolean
  hint?: ReactNode
  hintId?: string
  children: ReactNode
}) {
  const name = (
    <>
      {label}
      {required && <span className="ml-0.5 text-muted-foreground" aria-hidden>*</span>}
    </>
  )
  return (
    <div className="grid grid-cols-[7rem_1fr] gap-x-6 gap-y-1.5 py-5 first:pt-0">
      {htmlFor ? (
        <Label htmlFor={htmlFor} className="items-start pt-1.5 text-sm font-medium">
          {name}
        </Label>
      ) : (
        <div className="pt-1.5 text-sm font-medium">{name}</div>
      )}
      <div className="flex min-w-0 flex-col gap-2">
        {children}
        {hint && (
          <p id={hintId} className="text-xs text-muted-foreground">
            {hint}
          </p>
        )}
      </div>
    </div>
  )
}

export function FieldError({ id, children }: { id: string; children?: string }) {
  if (!children) return null
  return (
    <p id={id} role="alert" className="text-xs text-destructive">
      {children}
    </p>
  )
}

/** 一组互斥或多选的选项（分类、属性、邮费）。选中的是近黑实心 */
export function Chip({
  selected,
  disabled,
  onClick,
  role,
  children,
}: {
  selected: boolean
  disabled?: boolean
  onClick: () => void
  role?: "radio"
  children: ReactNode
}) {
  return (
    <button
      type="button"
      role={role}
      aria-checked={role ? selected : undefined}
      aria-pressed={role ? undefined : selected}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        "h-7 rounded-md border px-2.5 text-[13px] transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50",
        selected
          ? "border-primary bg-primary text-primary-foreground"
          : "border-border hover:bg-muted",
      )}
    >
      {children}
    </button>
  )
}

export function ImageTile({
  account,
  draftId,
  sha,
  url,
  index,
  total,
  busy,
  onMove,
  onRemove,
}: {
  account: string
  draftId: number
  sha: string
  url: string | null
  index: number
  total: number
  busy: boolean
  onMove: (to: number) => void
  onRemove: () => void
}) {
  return (
    <li className="group relative">
      <DraftImage account={account} draftId={draftId} sha={sha} url={url} size={96} className="border" />
      {index === 0 && (
        <span className="absolute bottom-1 left-1 rounded bg-black/60 px-1.5 py-0.5 text-[11px] font-medium text-white">
          首图
        </span>
      )}
      <div className="absolute top-1 right-1 flex gap-0.5 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100">
        {index > 0 && (
          <Button
            size="icon-xs"
            variant="secondary"
            disabled={busy}
            onClick={() => onMove(index - 1)}
            aria-label={`第 ${index + 1} 张往前移`}
          >
            <ArrowLeftIcon />
          </Button>
        )}
        {index < total - 1 && (
          <Button
            size="icon-xs"
            variant="secondary"
            disabled={busy}
            onClick={() => onMove(index + 1)}
            aria-label={`第 ${index + 1} 张往后移`}
          >
            <ArrowRightIcon />
          </Button>
        )}
        <Button
          size="icon-xs"
          variant="secondary"
          disabled={busy}
          onClick={onRemove}
          aria-label={`删掉第 ${index + 1} 张`}
        >
          <XIcon />
        </Button>
      </div>
    </li>
  )
}

export function PropertyRow({
  property,
  busy,
  onChoose,
}: {
  property: DraftProperty
  busy: boolean
  onChoose: (keys: string[]) => void
}) {
  const toggle = (key: string) => {
    const on = property.selected.includes(key)
    if (!property.multiple) {
      if (!on) onChoose([key])
      return
    }
    const next = on ? property.selected.filter((k) => k !== key) : [...property.selected, key]
    if (next.length) onChoose(next)
  }
  return (
    <div className="grid grid-cols-[6.5rem_1fr] items-start gap-3">
      <span className="pt-1 text-[13px] text-muted-foreground">{property.name}</span>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label={property.name}>
        {property.options.map((opt) => (
          <Chip
            key={opt.key}
            selected={property.selected.includes(opt.key)}
            disabled={busy}
            onClick={() => toggle(opt.key)}
          >
            {opt.name}
          </Chip>
        ))}
      </div>
    </div>
  )
}
