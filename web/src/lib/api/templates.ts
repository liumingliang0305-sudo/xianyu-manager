import { request } from "./client"

/** 提示词模板列表只带正文开头，完整内容在查看、编辑时读取 */
export interface PromptTemplateSummary {
  id: number
  name: string
  preview: string
  content_length: number
  created_at: number
  updated_at: number
}

export interface PromptTemplate extends Omit<PromptTemplateSummary, "preview" | "content_length"> {
  content: string
}

export interface PromptTemplateInput {
  name: string
  content: string
}

export const templatesApi = {
  promptTemplates: () =>
    request<{ templates: PromptTemplateSummary[] }>("/prompt-templates").then((r) => r.templates),

  promptTemplate: (templateId: number) =>
    request<PromptTemplate>(`/prompt-templates/${templateId}`),

  createPromptTemplate: (body: PromptTemplateInput) =>
    request<PromptTemplate>("/prompt-templates", { method: "POST", body: JSON.stringify(body) }),

  updatePromptTemplate: (templateId: number, body: PromptTemplateInput) =>
    request<PromptTemplate>(`/prompt-templates/${templateId}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  deletePromptTemplate: (templateId: number) =>
    request<{ ok: true }>(`/prompt-templates/${templateId}`, { method: "DELETE" }),
}
