// 插件的纯函数。background.js 和 popup.js 共用，不碰 chrome.* 接口，方便直接用 node 测。

export const DEFAULT_SERVER = "http://127.0.0.1:8000"

// 这几个 cookie 变了才算登录变了：账号、会话、保持登录标记。和后台 app/login.py 的 SAME_LOGIN_COOKIES 一致
export const LOGIN_COOKIES = ["unb", "cookie2", "havana_lgc_exp", "cookie3_bak_exp"]

const ROOT_DOMAIN = "goofish.com"

/** cookie 的 domain（可能带前导点）是不是 goofish.com 或它的子域 */
export function isGoofishDomain(domain) {
  const host = domain.replace(/^\./, "")
  return host === ROOT_DOMAIN || host.endsWith(`.${ROOT_DOMAIN}`)
}

/**
 * chrome.cookies.getAll 的结果压平成 name → value。
 * 同名 cookie 可能同时种在 .goofish.com 和某个子域上，以 .goofish.com 的为准（和后台 jar_to_cookies 一样）。
 */
export function flattenCookies(cookies) {
  const shared = {}
  const others = {}
  for (const cookie of cookies) {
    if (!isGoofishDomain(cookie.domain)) continue
    const target = cookie.domain.replace(/^\./, "") === ROOT_DOMAIN ? shared : others
    target[cookie.name] = cookie.value
  }
  return { ...others, ...shared }
}

/** 拼成 Cookie 请求头的格式，后台 /api/login/import 收的就是这个 */
export function cookieHeader(cookies) {
  return Object.entries(cookies)
    .map(([name, value]) => `${name}=${value}`)
    .join("; ")
}

/** 只用摘要判断登录是否变化，避免把会话 Cookie 复制到插件的本地存储。 */
export async function loginKey(cookies) {
  const values = LOGIN_COOKIES.map((name) => cookies[name] ?? "").join("\n")
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(values))
  return btoa(String.fromCharCode(...new Uint8Array(digest)))
}

/**
 * 有会话（cookie2）就算登录着。unb（账号 ID）浏览器里有时没有，网页照样能用，后台会自己找出是哪个账号；
 * 会话其实过期了的，后台确认时会说（401）
 */
export function isLoggedIn(cookies) {
  return Boolean(cookies.cookie2)
}

const LOCAL_HOSTS = ["127.0.0.1", "localhost"]

/**
 * 后台地址：本机的可以是 http，别的只能是 https，cookie 不能明文发出去。不合格时返回 null
 */
export function normalizeServer(text) {
  let url
  try {
    url = new URL(text.trim())
  } catch {
    return null
  }
  const local = LOCAL_HOSTS.includes(url.hostname)
  if (url.protocol === "https:" || (url.protocol === "http:" && local)) return url.origin
  return null
}

/** 本机的后台：manifest 里已经有访问权限 */
export function isLocalServer(server) {
  return LOCAL_HOSTS.includes(new URL(server).hostname)
}

/** 远程后台要单独向用户申请的访问权限，只要这一个地址（匹配规则里不写端口，任何端口都算） */
export function serverPermission(server) {
  const url = new URL(server)
  return { origins: [`${url.protocol}//${url.hostname}/*`] }
}

/**
 * 往哪些页面注入传话脚本（bridge.js）：插件里填的管理后台的主机，任何端口都算（开发时页面在 5173、接口在 8000）。
 * 本机的 127.0.0.1 和 localhost 两个写法都算
 */
export function bridgeMatches(server) {
  const url = new URL(server)
  if (LOCAL_HOSTS.includes(url.hostname)) return LOCAL_HOSTS.map((host) => `http://${host}/*`)
  return [`${url.protocol}//${url.hostname}/*`]
}

/** 闲鱼商品 ID：一串数字 */
export function isItemId(text) {
  return typeof text === "string" && /^\d{1,32}$/.test(text)
}

/** 闲鱼网页版的商品页 */
export function goofishItemUrl(itemId) {
  return `https://www.goofish.com/item?id=${itemId}`
}

/** 插件令牌：管理后台用户菜单里生成的，xymp_ 开头。不像令牌时返回 null */
export function normalizeToken(text) {
  const token = text.trim()
  return /^xymp_[\w-]{20,}$/.test(token) ? token : null
}

/**
 * 推送失败以后要不要等 cookie 变了再推。
 * 4xx 是这份 cookie 本身的问题（过期、缺字段、不是这个账号、归了别的用户）或者插件令牌不对，
 * 原样再推也一样（换了令牌会重新推）；
 * 429 限流和 5xx（风控、平台出错）是暂时的，定时任务会再试。
 */
export function isFinalFailure(status) {
  return status >= 400 && status < 500 && status !== 429
}

const PDD_HOST = "mobile.yangkeduo.com"

/** 拼多多的手机网页版（商品页、登录页都在这个域名上） */
export function isPddPage(url) {
  try {
    return new URL(url).hostname === PDD_HOST
  } catch {
    return false
  }
}

/** 拼多多商品页：goods.html、goods1.html、goods2.html…（App 里分享出来的短链打开以后也是这个） */
export function isPddGoodsPage(url) {
  try {
    const { protocol, hostname, pathname } = new URL(url)
    return protocol === "https:" && hostname === PDD_HOST && /^\/goods\d*\.html$/.test(pathname)
  } catch {
    return false
  }
}
