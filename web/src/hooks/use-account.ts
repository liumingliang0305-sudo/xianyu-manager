import { createContext, useContext } from "react"
import type { Account } from "@/lib/api"

interface AccountContextValue {
  accounts: Account[]
  /** 当前账号 unb；还没加载完或没有账号时是 null */
  account: string | null
  setAccount: (id: string) => void
  isLoading: boolean
  error: unknown
}

export const AccountContext = createContext<AccountContextValue | null>(null)

export function useAccount(): AccountContextValue {
  const value = useContext(AccountContext)
  if (!value) throw new Error("useAccount 必须在 AccountProvider 里用")
  return value
}

/** 页面里用：外层 AppShell 已经保证有账号才渲染页面。 */
export function useCurrentAccount(): string {
  const { account } = useAccount()
  if (!account) throw new Error("当前没有选中的账号")
  return account
}
