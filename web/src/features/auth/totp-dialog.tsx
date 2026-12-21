import { useMutation } from "@tanstack/react-query"
import { Loader2Icon } from "lucide-react"
import { useState } from "react"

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
import { Label } from "@/components/ui/label"
import { useUser } from "@/hooks/use-auth"
import { api, errorMessage } from "@/lib/api"

export function TotpDialog({ onClose }: { onClose: () => void }) {
  const { username, totp_enabled: enabled } = useUser()
  const [password, setPassword] = useState("")
  const [code, setCode] = useState("")
  const setup = useMutation({
    mutationFn: () => api.setupTotp(password),
    gcTime: 0,
    onSuccess: () => setPassword(""),
  })
  const confirm = useMutation({
    mutationFn: (ticket: string) => api.confirmTotp(ticket, code),
    gcTime: 0,
    onSuccess: () => setup.reset(),
  })
  const pending = setup.isPending || confirm.isPending
  const error = setup.error ?? confirm.error
  const recovery = confirm.data

  return (
    <Dialog open onOpenChange={(open) => !open && !pending && !recovery && onClose()}>
      <DialogContent showCloseButton={!pending && !recovery}>
        <DialogHeader>
          <DialogTitle>{recovery ? "保存一次性恢复码" : "两步验证"}</DialogTitle>
          <DialogDescription>
            {recovery
              ? "验证器已绑定。手机丢失时，可用密码和恢复码登录一次。请单独保管，关闭后无法再查看。"
              : enabled
                ? "已绑定验证器。每次登录都要输入动态验证码。更换手机或用过恢复码后，请联系管理员重新绑定。"
                : setup.data
                  ? "请在 10 分钟内用验证器应用扫码，输入应用中显示的 6 位数字。"
                  : "先输入当前密码。绑定后，其他浏览器需要重新登录，插件也要重新绑定。"}
          </DialogDescription>
        </DialogHeader>
        {recovery || enabled ? (
          <>
            {recovery && (
              <code className="select-all rounded-md bg-muted p-3 text-center text-sm break-all" translate="no">
                {recovery}
              </code>
            )}
            <DialogFooter>
              <Button onClick={onClose}>{recovery ? "已保存恢复码" : "知道了"}</Button>
            </DialogFooter>
          </>
        ) : (
          <form
            className="grid gap-4"
            onSubmit={(event) => {
              event.preventDefault()
              if (setup.data) confirm.mutate(setup.data.ticket)
              else setup.mutate()
            }}
          >
            {setup.data ? (
              <>
                <img className="mx-auto size-48" src={setup.data.qr} alt="验证器绑定二维码" />
                <details className="min-w-0 text-xs text-muted-foreground">
                  <summary className="cursor-pointer">无法扫码？手动输入密钥</summary>
                  <code className="mt-2 block select-all break-all" translate="no">{setup.data.secret}</code>
                </details>
                <div className="grid gap-1.5">
                  <Label htmlFor="totp-code">动态验证码</Label>
                  <Input
                    id="totp-code"
                    autoFocus
                    autoComplete="one-time-code"
                    inputMode="numeric"
                    pattern="[0-9]{6}"
                    value={code}
                    onChange={(event) => setCode(event.target.value)}
                    required
                  />
                </div>
              </>
            ) : (
              <div className="grid gap-1.5">
                <input type="text" name="username" autoComplete="username" value={username} hidden readOnly />
                <Label htmlFor="totp-password">当前密码</Label>
                <Input
                  id="totp-password"
                  autoFocus
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  required
                />
              </div>
            )}
            {error && <p role="alert" className="text-xs text-destructive">{errorMessage(error)}</p>}
            <DialogFooter>
              <Button type="button" variant="outline" disabled={pending} onClick={onClose}>取消</Button>
              <Button type="submit" disabled={pending}>
                {pending && <Loader2Icon className="animate-spin" />}
                {setup.data ? "确认绑定" : "获取二维码"}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
