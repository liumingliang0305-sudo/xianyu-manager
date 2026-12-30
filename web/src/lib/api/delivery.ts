import { request } from "./client"
import { imageBlob } from "./images"
import { itemsPath } from "./paths"
import type { Order } from "./orders"

export type MaterialKind = "code" | "text" | "image"

export interface Material {
  id: number
  kind: MaterialKind
  preview: string
  created_at: number | null
  sent: boolean
}

export type NewMaterial = { kind: "code" | "text"; content: string } | { kind: "image"; file: File }

export function deliveryApi(account: string, item: string) {
  const path = `${itemsPath(account)}/${encodeURIComponent(item)}/delivery`
  return {
    list: (order?: Order) =>
      request<{ root: string; materials: Material[] }>(
        path + (order ? `?order_id=${encodeURIComponent(order.order_id)}` : ""),
      ),
    add: (input: NewMaterial) =>
      input.kind === "image"
        ? request<{ added: number }>(path + "/images", {
            method: "POST",
            headers: { "content-type": input.file.type || "application/octet-stream" },
            body: input.file,
          })
        : request<{ added: number }>(path, { method: "POST", body: JSON.stringify(input) }),
    image: (id: number) => imageBlob(`/api${path}/${id}/image`),
    remove: (id: number) => request(`${path}/${id}`, { method: "DELETE" }),
    send: (id: number, order: Order) =>
      request(`${path}/${id}/send`, {
        method: "POST",
        body: JSON.stringify({ order_id: order.order_id, peer_id: order.peer_id }),
      }),
  }
}
