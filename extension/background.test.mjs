import assert from "node:assert/strict"
import test from "node:test"

test("升级清掉旧 Cookie 指纹，两个导入入口都只在插件授权失效时清掉令牌", async (t) => {
  const session = "mock-session-cookie"
  const token = "xymp_" + "a".repeat(32)
  const saved = { token, lastKey: session }
  const cookies = []
  const events = {}
  const event = (name) => ({ addListener: (fn) => { events[name] = fn } })
  const noop = async () => {}
  globalThis.chrome = {
    storage: {
      local: {
        get: async () => ({ ...saved }),
        set: async (values) => Object.assign(saved, values),
        remove: async (keys) => {
          for (const key of [keys].flat()) delete saved[key]
        },
      },
      onChanged: event("storage"),
    },
    action: { setBadgeText: noop, setBadgeBackgroundColor: noop },
    cookies: { onChanged: event("cookie"), getAll: async () => cookies },
    scripting: { registerContentScripts: noop, unregisterContentScripts: noop },
    permissions: { onAdded: event("permission") },
    alarms: { onAlarm: event("alarm"), get: async () => ({}) },
    runtime: { onInstalled: event("install"), onStartup: event("startup"), onMessage: event("message") },
  }
  t.after(() => { delete globalThis.chrome })
  let code = "auth_required"
  t.mock.method(globalThis, "fetch", async () => Response.json({ code }, { status: 401 }))
  await import("./background.js")
  const send = (type) => new Promise((resolve) => events.message({ type, data: {} }, {}, resolve))

  events.install()
  await new Promise((resolve) => setImmediate(resolve))
  assert.equal(saved.lastKey, undefined)
  cookies.push({ domain: "goofish.com", name: "cookie2", value: session })
  await send("sync")
  assert.equal(saved.token, token) // 闲鱼登录失效，插件令牌继续有效
  assert.ok(saved.lastKey && !saved.lastKey.includes(session))

  code = "unauthenticated"
  for (const [type, field] of [["sync", "status"], ["import-pdd", "pddStatus"]]) {
    saved.token = token
    await send(type)
    assert.equal(saved.token, undefined)
    assert.equal(saved.lastKey, undefined)
    assert.match(saved[field].message, /重新绑定/)
    assert.ok(!JSON.stringify(saved).includes(token))
  }
})
