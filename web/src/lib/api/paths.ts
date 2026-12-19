export const itemsPath = (account: string) => `/accounts/${encodeURIComponent(account)}/items`
export const draftsPath = (account: string) => `/accounts/${encodeURIComponent(account)}/drafts`
export const ordersPath = (account: string) => `/accounts/${encodeURIComponent(account)}/orders`

export const autoSyncPath = (account: string) => `/accounts/${encodeURIComponent(account)}/autosync`
export const convPath = (account: string, cid: string) =>
  `/accounts/${encodeURIComponent(account)}/conversations/${encodeURIComponent(cid)}`
