import { useMutation } from "@tanstack/react-query"
import { Loader2Icon } from "lucide-react"
import { useState } from "react"

import { Brand } from "@/components/brand"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { api, ApiError, errorMessage } from "@/lib/api"

/**
 * 登录页：用户名和密码。没有注册入口，用户由管理员在命令行里建（xym users add）。
 * 登录成功后留在原来的网址上，直接进要去的那一页。
 */
export function LoginPage() {
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [challenge, setChallenge] = useState(false)
  const [code, setCode] = useState("")
  const signIn = useMutation({
    mutationFn: () => api.signIn(username, password, code.trim()),
    onError: (error) => {
      if (error instanceof ApiError && error.code === "totp_required") setChallenge(true)
    },
  })
  const error = signIn.error instanceof ApiError && signIn.error.code === "totp_required"
    ? ""
    : signIn.error && errorMessage(signIn.error)

  return (
    <main className="flex min-h-svh flex-col items-center justify-center gap-4 bg-frame px-4 py-10">
      <div className="w-full max-w-[360px] rounded-2xl border bg-background px-8 pt-8 pb-7">
        <Brand />
        <h1 className="mt-6 text-[22px] font-semibold">{challenge ? "两步验证" : "登录"}</h1>
        <p className="mt-1 text-[13px] text-muted-foreground">
          {challenge ? "打开验证器，输入当前的 6 位数字。手机丢失时可用一次性恢复码。" : "用管理员给你建的用户名和密码登录。"}
        </p>
        <form
          className="mt-6 flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault()
            signIn.mutate()
          }}
        >
          <div className="flex flex-col gap-2" hidden={challenge}>
            <Label htmlFor="login-username">用户名</Label>
            <Input
              id="login-username"
              name="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              autoFocus
              required
              className="h-9"
            />
          </div>
          <div className="flex flex-col gap-2" hidden={challenge}>
            <Label htmlFor="login-password">密码</Label>
            <Input
              id="login-password"
              name="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              aria-invalid={!!error}
              aria-describedby={error ? "login-error" : undefined}
              required
              className="h-9"
            />
          </div>
          {challenge && (
            <div className="flex flex-col gap-2">
              <Label htmlFor="login-code">动态验证码或恢复码</Label>
              <Input
                id="login-code"
                name="code"
                value={code}
                onChange={(e) => setCode(e.target.value)}
                autoComplete="one-time-code"
                autoCapitalize="none"
                spellCheck={false}
                aria-invalid={!!error}
                aria-describedby={error ? "login-error" : undefined}
                autoFocus
                required
                className="h-9 font-mono"
              />
            </div>
          )}
          {error && (
            <p id="login-error" role="alert" className="text-xs text-destructive">
              {error}
            </p>
          )}
          <Button type="submit" className="mt-1 h-9" disabled={signIn.isPending}>
            {signIn.isPending && <Loader2Icon className="animate-spin" />}
            {signIn.isPending ? "正在登录…" : challenge ? "验证并登录" : "登录"}
          </Button>
          {challenge && (
            <Button type="button" variant="ghost" disabled={signIn.isPending} onClick={() => {
              setChallenge(false)
              setCode("")
              setPassword("")
              signIn.reset()
            }}>
              返回密码登录
            </Button>
          )}
        </form>
      </div>
      <p className="text-xs text-muted-foreground">
        还没有账号？找管理员用 <code className="font-mono">xym users add</code> 建一个。
      </p>
    </main>
  )
}
