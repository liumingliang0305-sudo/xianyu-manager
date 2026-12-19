import { accountsApi } from "./api/accounts"
import { itemsApi } from "./api/items"
import { ordersApi } from "./api/orders"
import { messagesApi } from "./api/messages"
import { searchApi } from "./api/search"
import { draftsApi } from "./api/drafts"
import { pddApi } from "./api/pdd"
import { sourcesApi } from "./api/sources"
import { templatesApi } from "./api/templates"
import { feedbackApi } from "./api/feedback"
import { agentApi } from "./api/agent"

export type * from "./api/accounts"
export type * from "./api/items"
export type * from "./api/orders"
export type * from "./api/messages"
export type * from "./api/search"
export type * from "./api/drafts"
export type * from "./api/pdd"
export type * from "./api/sources"
export type * from "./api/templates"
export type * from "./api/feedback"
export type * from "./api/agent"
export { ApiError, errorMessage } from "./api/client"
export { draftImage, sourceImage, feedbackImage } from "./api/images"
export { subscribeMessages, streamAgentReply } from "./api/streams"

export const api = {
  ...accountsApi,
  ...itemsApi,
  ...ordersApi,
  ...messagesApi,
  ...searchApi,
  ...draftsApi,
  ...pddApi,
  ...sourcesApi,
  ...templatesApi,
  ...feedbackApi,
  ...agentApi,
}
