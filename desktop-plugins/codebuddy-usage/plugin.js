/**
 * codebuddy-usage — CodeBuddy credits (积分) in the Hermes Desktop status bar, like the VS Code
 * extension "CodeBuddy Usage": chip "⚡ 2830.67", click → remaining / total, and the packages (or, for the
 * WorkBuddy account pool, the accounts) that still have credits.
 *
 * Data: the gateway's `model.options` usage cache for provider `codebuddy` (this machine's CodeBuddy
 * sign-in), else `workbuddy` (the pool's accounts when a pool is set), filled by hermes-kit's providers.
 * This plugin makes no network calls and never touches credentials.
 * Window labels: "Credits <remain>/<total>", then "<name> <left>/<size>[ · until <date>]"
 * (older gateways: "pkg|<name>|<left>/<size>|<expires>").
 */
import {
  cn, haptic, host, Popover, PopoverContent, PopoverTrigger, usePluginI18n, useQuery
} from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'codebuddy-usage'
const SHOW_PACKAGES = 6
const WARN_LEFT = 25 // % left
const ERROR_LEFT = 10

const STRINGS = {
  en: {
    title: 'CodeBuddy credits — click for details',
    remaining: 'Remaining',
    packages: (n, shown) => (n > shown ? `${n} with credits, showing ${shown}` : `${n} with credits`),
    pkg: 'Package / account', left: 'Left', total: 'Total', expires: 'Expires',
    noProvider: 'CodeBuddy provider not found — install hermes-kit and rerun bootstrap.',
    loading: 'Loading… (the first request only starts the refresh)',
    refresh: 'Refresh', refreshing: 'Refreshing…', failed: 'Refresh failed',
    auto: 'Refreshes every 2 minutes · costs no credits'
  },
  zh: {
    title: 'CodeBuddy 积分 — 点击查看详情',
    remaining: '剩余',
    packages: (n, shown) => (n > shown ? `${n} 项有余额，显示前 ${shown} 项` : `${n} 项有余额`),
    pkg: '套餐 / 账号', left: '剩余', total: '总量', expires: '到期',
    noProvider: '没找到 CodeBuddy 提供方 —— 装好 hermes-kit 后重跑 bootstrap。',
    loading: '加载中…（第一次请求只会触发刷新）',
    refresh: '刷新', refreshing: '刷新中…', failed: '刷新失败',
    auto: '每 2 分钟自动刷新 · 不消耗积分'
  }
}

function useUsage() {
  return useQuery({
    queryKey: ['codebuddy-usage-plugin'],
    queryFn: () => host.request('model.options', { explicit_only: true }),
    refetchInterval: 120_000,
    staleTime: 60_000
  })
}

function windowsOf(row) {
  const u = row && row.usage
  if (!u) return []
  if (Array.isArray(u.windows)) return u.windows
  if (Array.isArray(u.accounts) && u.accounts.length) return u.accounts[0].windows || []
  return []
}

function parse(windows) {
  let remain = null, total = null
  const packages = []
  for (const w of windows) {
    const label = String(w.label || '')
    const m = label.match(/^Credits\s+([\d.]+)\/([\d.]+)/)
    if (m) { remain = parseFloat(m[1]); total = parseFloat(m[2]); continue }
    if (label.startsWith('pkg|')) {
      const [, name, amounts, expires] = label.split('|')
      const [left, size] = String(amounts || '').split('/').map(parseFloat)
      packages.push({ name, left, size, expires: expires || '' })
      continue
    }
    const r = label.match(/^(.+) (-?[\d.]+)\/([\d.]+)(?: · until (\S+))?$/)
    if (r) packages.push({ name: r[1], left: parseFloat(r[2]), size: parseFloat(r[3]), expires: r[4] || '' })
  }
  packages.sort((a, b) => String(a.expires).localeCompare(String(b.expires)))
  return { remain, total, packages }
}

const fmt = n => (n == null || isNaN(n) ? '—' : Number(n).toLocaleString(undefined, { maximumFractionDigits: 2 }))

function tint(pctLeft) {
  if (pctLeft == null) return undefined
  if (pctLeft <= ERROR_LEFT) return { color: 'var(--ui-red, #ef4444)' }
  if (pctLeft <= WARN_LEFT) return { color: 'var(--ui-yellow, #eab308)' }
  return undefined
}

const muted = text => jsx('div', { className: 'text-[0.625rem] text-(--ui-text-quaternary)', children: text })

function Bolt() {
  return jsx('svg', {
    width: 11, height: 11, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 2,
    strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true,
    children: jsx('path', { d: 'M13 2 3 14h9l-1 8 10-12h-9l1-8z' })
  })
}

function Chip() {
  const t = usePluginI18n(ID)
  const q = useUsage()
  const rows = (q.data && q.data.providers) || []
  const row = rows.find(r => r.slug === 'codebuddy') || rows.find(r => r.slug === 'workbuddy')
  const { remain, total, packages } = parse(windowsOf(row))
  const pctLeft = remain != null && total ? (remain / total) * 100 : null

  let status = null
  if (q.data && !row) status = t('noProvider')
  else if (remain == null) status = (row && row.usage && row.usage.reason) || t('loading')

  const cell = (text, cls) => jsx('td', { className: cn('px-1 py-0.5 tabular-nums', cls), children: text })
  const shown = packages.slice(0, SHOW_PACKAGES)

  return jsxs(Popover, {
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsxs('button', {
          type: 'button',
          title: t('title'),
          onClick: () => haptic('tap'),
          style: tint(pctLeft),
          className: cn(
            'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] tabular-nums whitespace-nowrap transition-colors',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          children: [jsx(Bolt, {}, 'b'), jsx('span', { children: remain == null ? 'CodeBuddy —' : fmt(remain) }, 't')]
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        className: 'w-96',
        children: jsxs('div', {
          className: 'flex flex-col gap-2 p-1 text-[0.6875rem]',
          children: [
            jsx('div', { className: 'text-xs font-semibold', children: 'CodeBuddy Credits' }),
            status ? muted(status) : null,
            remain != null
              ? jsxs('div', {
                  children: [
                    jsx('span', { className: 'text-(--ui-text-secondary)', children: `${t('remaining')}: ` }),
                    jsx('b', { className: 'tabular-nums', children: fmt(remain) }),
                    ` / ${fmt(total)}`,
                    pctLeft != null ? ` (${pctLeft.toFixed(1)}%)` : ''
                  ]
                })
              : null,
            packages.length ? muted(t('packages', packages.length, shown.length)) : null,
            shown.length
              ? jsx('table', {
                  className: 'w-full border-collapse',
                  children: [
                    jsx('thead', {
                      children: jsxs('tr', {
                        className: 'text-(--ui-text-secondary)',
                        children: [
                          cell(t('pkg'), 'text-left'), cell(t('left'), 'text-right'),
                          cell(t('total'), 'text-right'), cell(t('expires'), 'text-right')
                        ]
                      })
                    }, 'h'),
                    jsx('tbody', {
                      children: shown.map((p, i) =>
                        jsxs('tr', {
                          children: [
                            cell(p.name, 'max-w-40 truncate text-left'), cell(fmt(p.left), 'text-right'),
                            cell(fmt(p.size), 'text-right'), cell(p.expires || '—', 'text-right whitespace-nowrap')
                          ]
                        }, i)
                      )
                    }, 'b')
                  ]
                })
              : null,
            jsxs('div', {
              className: 'flex items-center justify-between gap-2 border-t border-(--ui-stroke-secondary) pt-2',
              children: [
                muted(q.isFetching ? t('refreshing') : q.isError ? t('failed') : t('auto')),
                jsx('button', {
                  type: 'button',
                  className: 'text-(--ui-accent) hover:underline',
                  onClick: () => q.refetch(),
                  children: t('refresh')
                })
              ]
            })
          ]
        })
      })
    ]
  })
}

export default {
  id: ID,
  name: 'CodeBuddy Usage',
  register(ctx) {
    ctx.i18n.register(STRINGS)
    // Passed as `data` (no top-level render) so the item keeps its toggleLabel: the status bar's
    // right-click "Show in status bar" menu lists only items that have one.
    const zh = /^zh/i.test((globalThis.navigator && navigator.language) || '')
    ctx.register({
      id: 'chip', area: 'statusBar.right', order: 111,
      data: { id: 'codebuddy-usage', toggleLabel: zh ? 'CodeBuddy 积分' : 'CodeBuddy credits', render: () => jsx(Chip, {}) }
    })
  }
}
