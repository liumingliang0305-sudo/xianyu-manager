import assert from "node:assert/strict"
import test from "node:test"
import {
  bridgeMatches, cookieHeader, flattenCookies, goofishItemUrl, isFinalFailure,
  isGoofishDomain, isItemId, isLocalServer, isLoggedIn, isPddGoodsPage, isPddPage,
  loginKey, normalizeServer, normalizeToken, serverPermission,
} from "./lib.js"

test("闲鱼 cookie 只认根域和子域，根域同名值优先", () => {
  assert.ok(isGoofishDomain(".goofish.com"))
  assert.ok(isGoofishDomain("www.goofish.com"))
  assert.equal(isGoofishDomain("notgoofish.com"), false)
  const cookies = flattenCookies([
    { domain: ".goofish.com", name: "cookie2", value: "shared" },
    { domain: "www.goofish.com", name: "cookie2", value: "local" },
    { domain: "goofish.com.example", name: "private", value: "other" },
  ])
  assert.deepEqual(cookies, { cookie2: "shared" })
  assert.equal(cookieHeader(cookies), "cookie2=shared")
  assert.ok(isLoggedIn(cookies))
  assert.equal(isLoggedIn({ unb: "1" }), false)
})

test("插件缓存登录摘要，保留去重能力且不保存 Cookie 原文", async () => {
  const cookies = { unb: "42", cookie2: "example-session-value" }
  const key = await loginKey(cookies)
  assert.ok(!key.includes(cookies.cookie2))
  assert.equal(atob(key).length, 32)
  assert.equal(key, await loginKey({ ...cookies, unrelated: "x" }))
  assert.notEqual(key, await loginKey({ ...cookies, cookie2: "changed" }))
})

test("后台地址规范化并生成浏览器权限", () => {
  assert.equal(normalizeServer(" https://example.org:8443/api "), "https://example.org:8443")
  assert.equal(normalizeServer("http://localhost:8000"), "http://localhost:8000")
  for (const url of ["http://example.org", "file:///tmp", "???"]) {
    assert.equal(normalizeServer(url), null)
  }
  assert.ok(isLocalServer("http://127.0.0.1"))
  assert.deepEqual(serverPermission("https://example.org:8443"), { origins: ["https://example.org/*"] })
  assert.deepEqual(bridgeMatches("http://localhost:8000"), ["http://127.0.0.1/*", "http://localhost/*"])
})

test("插件令牌和商品 ID 只接收支持的格式", () => {
  const token = "xymp_" + "a-".repeat(10)
  assert.equal(normalizeToken(" " + token), token)
  assert.equal(normalizeToken(token.slice(0, -1)), null)
  assert.equal(normalizeToken("Bearer " + token), null)
  assert.ok(isItemId("123"))
  assert.equal(isItemId("1".repeat(33)), false)
  assert.equal(goofishItemUrl("123"), "https://www.goofish.com/item?id=123")
  assert.ok(isFinalFailure(401))
  assert.equal(isFinalFailure(429), false)
  assert.equal(isFinalFailure(502), false)
})

test("拼多多手机商品页识别域名、协议和路径", () => {
  const host = "mobile.yangkeduo.com"
  assert.ok(isPddPage("https://" + host + "/login.html"))
  for (const path of ["goods.html", "goods2.html?goods_id=42"]) {
    assert.ok(isPddGoodsPage("https://" + host + "/" + path))
  }
  for (const url of ["bad", "https://" + host + ".example/goods.html", "http://" + host + "/goods.html", "https://" + host + "/login.html"]) {
    assert.equal(isPddGoodsPage(url), false)
  }
})
