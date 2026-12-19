import { lazy } from "react"
import { Navigate, Route, Routes } from "react-router"

import { AppShell } from "@/components/app-shell"
import { EmptyState } from "@/components/states"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { LoginPage } from "@/features/auth/login-page"
import { AccountProvider } from "@/hooks/account-provider"
import { useAuth } from "@/hooks/use-auth"
import { checkSession } from "@/lib/auth"

const AccountsPage = lazy(() =>
  import("@/features/accounts/accounts-page").then((m) => ({ default: m.AccountsPage })),
)
const AgentPage = lazy(() =>
  import("@/features/agent/agent-page").then((m) => ({ default: m.AgentPage })),
)
const FeedbackPage = lazy(() =>
  import("@/features/feedback/feedback-page").then((m) => ({ default: m.FeedbackPage })),
)
const ItemEditPage = lazy(() =>
  import("@/features/items/item-edit-page").then((m) => ({ default: m.ItemEditPage })),
)
const ItemsPage = lazy(() =>
  import("@/features/items/items-page").then((m) => ({ default: m.ItemsPage })),
)
const MessagesPage = lazy(() =>
  import("@/features/messages/messages-page").then((m) => ({ default: m.MessagesPage })),
)
const OrdersPage = lazy(() =>
  import("@/features/orders/orders-page").then((m) => ({ default: m.OrdersPage })),
)
const PddPage = lazy(() =>
  import("@/features/pdd/pdd-page").then((m) => ({ default: m.PddPage })),
)
const PublishPage = lazy(() =>
  import("@/features/publish/publish-page").then((m) => ({ default: m.PublishPage })),
)
const SearchPage = lazy(() =>
  import("@/features/search/search-page").then((m) => ({ default: m.SearchPage })),
)
const SourcesPage = lazy(() =>
  import("@/features/sources/sources-page").then((m) => ({ default: m.SourcesPage })),
)
const TemplatesPage = lazy(() =>
  import("@/features/templates/templates-page").then((m) => ({ default: m.TemplatesPage })),
)

export default function App() {
  const auth = useAuth()
  if (auth.status === "checking") {
    // 打开页面时拿 cookie 换访问令牌，一般一眨眼就好
    return (
      <div className="flex min-h-svh items-center justify-center bg-frame" aria-busy="true">
        <Skeleton className="h-64 w-[360px] rounded-2xl" />
      </div>
    )
  }
  if (auth.status === "offline") {
    return (
      <main className="flex min-h-svh items-center justify-center bg-frame">
        <EmptyState
          title="连不上后台"
          action={<Button onClick={() => void checkSession()}>重试</Button>}
        >
          {auth.message}
        </EmptyState>
      </main>
    )
  }
  if (auth.status === "signed-out") return <LoginPage />
  return (
    // 换了用户整个重新挂载，上一个用户选的账号、页面状态不会带过来
    <AccountProvider key={auth.user.id}>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/items" replace />} />
          <Route path="items" element={<ItemsPage />} />
          <Route path="items/:itemId/edit" element={<ItemEditPage />} />
          <Route path="publish" element={<PublishPage />} />
          <Route path="orders" element={<OrdersPage />} />
          <Route path="messages" element={<MessagesPage />} />
          <Route path="search" element={<SearchPage />} />
          <Route path="accounts" element={<AccountsPage />} />
          <Route path="pdd" element={<PddPage />} />
          <Route path="sources" element={<SourcesPage />} />
          <Route path="agent" element={<AgentPage />} />
          <Route path="templates" element={<TemplatesPage />} />
          <Route path="feedback" element={<FeedbackPage />} />
          <Route path="*" element={<Navigate to="/items" replace />} />
        </Route>
      </Routes>
    </AccountProvider>
  )
}
