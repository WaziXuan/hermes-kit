/**
 * antigravity-usage — Antigravity plan quota in the Hermes Desktop status bar.
 *
 * Status bar text, per Antigravity model group (Gemini, Claude/GPT, ...):
 *   auto (default): Gemini 5h 1% · 4h 57m      — switches to the weekly window
 *                   once it is 75%+ used and tighter than the 5h window
 *   both:           Gemini 5h 1% · 4h 57m | Week 1% · 6d 23h  (VS Code Codex-Usage style)
 *   5h / week:      that window only
 * Tint turns yellow at 75% used and red at 90% used (any window).
 * Click → popover with a bar and the exact reset time for every window, the
 * mode switch, a used/remaining toggle and a refresh button.
 *
 * Data: the gateway's `model.options` usage cache (the same one the model
 * picker and `/usage` read). For the `antigravity-oauth` provider that cache
 * is filled by the provider plugin's `agy -p /usage` call, which costs no
 * model turn. This plugin makes no network calls, runs nothing and never
 * touches credentials.
 */
import {
  cn, haptic, host, Popover, PopoverContent, PopoverTrigger, usePluginI18n, useQuery, useValue
} from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'antigravity-usage'
const SHOW_REMAINING_KEY = 'showRemaining'
const MODE_KEY = 'displayMode'
const WARN_AT = 75 // % used
const ERROR_AT = 90 // % used

let pluginCtx = null

const STRINGS = {
  en: {
    title: 'Antigravity usage — click for details',
    noData: 'no data',
    notSignedIn: slug => `Antigravity is not signed in. Run \`hermes auth add ${slug}\`.`,
    noProvider: 'No Antigravity provider found. Install hermes-antigravity-oauth (npx hermes-antigravity-oauth).',
    loading: 'Waiting for the first /usage read…',
    noQuotaProvider: slug => `${slug} does not report quota to Hermes, so there is nothing to show. antigravity-oauth does.`,
    oauthTooOld: 'No quota yet. If this persists, antigravity-oauth may be older than 0.1.7 (the catalog pin is 0.1.2): update with `npx hermes-antigravity-oauth --force`.',
    used: 'used',
    left: 'left',
    resets: 'Resets',
    unknown: 'unknown',
    showRemaining: 'Show remaining instead of used',
    statusBar: 'Status bar',
    modeAuto: 'Auto',
    mode5h: '5h',
    modeWeek: 'Week',
    modeBoth: 'Both',
    modeHint: `Auto shows the 5h window and switches to Week once the weekly window is ${WARN_AT}%+ used and tighter than 5h.`,
    refresh: 'Refresh',
    refreshing: 'Refreshing…',
    failed: 'Failed to load — click Refresh',
    auto: 'Auto-refreshes every minute · no model turn used'
  },
  zh: {
    title: 'Antigravity 额度 — 点击查看详情',
    noData: '无数据',
    notSignedIn: slug => `Antigravity 未登录，请运行 \`hermes auth add ${slug}\`。`,
    noProvider: '没有找到 Antigravity provider，请先安装 hermes-antigravity-oauth（npx hermes-antigravity-oauth）。',
    loading: '等待第一次 /usage 读取…',
    noQuotaProvider: slug => `${slug} 不向 Hermes 报告额度，所以没有可显示的数据。antigravity-oauth 会报告。`,
    oauthTooOld: '暂无额度数据。如果一直这样，可能是 antigravity-oauth 低于 0.1.7（插件目录里是 0.1.2），请用 `npx hermes-antigravity-oauth --force` 更新。',
    used: '已用',
    left: '剩余',
    resets: '重置于',
    unknown: '未知',
    showRemaining: '显示剩余而不是已用',
    statusBar: '底栏显示',
    modeAuto: '自动',
    mode5h: '5 小时',
    modeWeek: '周',
    modeBoth: '都显示',
    modeHint: `自动：平时显示 5 小时额度；周额度用到 ${WARN_AT}% 以上且比 5 小时更紧张时，改显示周额度。`,
    refresh: '刷新',
    refreshing: '刷新中…',
    failed: '读取失败 — 点刷新重试',
    auto: '每分钟自动刷新 · 不消耗模型额度'
  }
}

// ── data ─────────────────────────────────────────────────────────────────────
function useUsage(sessionId) {
  return useQuery({
    queryKey: ['antigravity-usage-plugin', sessionId || ''],
    queryFn: () =>
      host.request('model.options', sessionId ? { explicit_only: true, session_id: sessionId } : { explicit_only: true }),
    refetchInterval: 60_000,
    staleTime: 30_000
  })
}

// Every Antigravity provider plugin registers a slug containing "antigravity"
// (antigravity-oauth, antigravity-subscription-directsdk, antigravity-acp,
// antigravity-agy, ...). Pick, in order: the provider the focused chat runs on,
// then one that actually reports quota windows, then a signed-in one.
const PREFERRED = ['antigravity-oauth', 'antigravity-subscription-directsdk']
// Providers known not to hand quota to Hermes (no fetch_account_usage hook).
const NO_QUOTA = ['antigravity-acp', 'antigravity-acp-replay', 'antigravity-agy']

function findRow(data) {
  const rows = ((data && data.providers) || []).filter(r => /antigravity/i.test(r.slug || ''))
  if (!rows.length) return null
  const current = String((data && data.provider) || '').toLowerCase()
  const rank = r => PREFERRED.indexOf(r.slug) < 0 ? PREFERRED.length : PREFERRED.indexOf(r.slug)
  const byPref = [...rows].sort((a, b) => rank(a) - rank(b))
  return (
    rows.find(r => r.slug === current && windowsOf(r).length) ||
    byPref.find(r => windowsOf(r).length) ||
    rows.find(r => r.slug === current) ||
    byPref.find(r => r.authenticated !== false) ||
    byPref[0]
  )
}

function windowsOf(row) {
  const u = row && row.usage
  if (!u) return []
  if (Array.isArray(u.windows)) return u.windows
  if (Array.isArray(u.accounts) && u.accounts.length) return u.accounts[0].windows || []
  return []
}

// Window labels differ per provider plugin:
//   antigravity-oauth:                  "Gemini 5h", "Gemini 7d", "Claude/GPT 5h (bucket)"
//   antigravity-subscription-directsdk: "Gemini (5h)", "Gemini (Weekly)"
// → { group: 'Gemini', short: '5h' | 'Week' | 'Day', extra: '(bucket)' }
const WINDOW_RE = /^(.*?)[\s(]*\b(5h|5-hour|7d|1d|24h|weekly|daily|week|day)\b\)?\s*(.*)$/i

function splitLabel(label) {
  const text = String(label || '').trim()
  const m = text.match(WINDOW_RE)
  if (!m) return { group: text || 'Quota', short: '' }
  const kind = m[2].toLowerCase()
  const short = /^(5h|5-hour)$/.test(kind) ? '5h' : /^(7d|weekly|week)$/.test(kind) ? 'Week' : 'Day'
  const group = m[1].replace(/[\s(·:-]+$/, '').trim() || 'Quota'
  const extra = (m[3] || '').trim()
  return { group, short: extra ? `${short} ${extra}` : short }
}

const ORDER = { '5h': 0, Day: 1, Week: 2 }

function groupWindows(windows) {
  const groups = []
  const byName = {}
  for (const w of windows) {
    const { group, short } = splitLabel(w.label)
    if (!byName[group]) groups.push((byName[group] = { name: group, windows: [] }))
    byName[group].windows.push({ ...w, short })
  }
  const order = w => ORDER[String(w.short).split(' ')[0]] ?? 9
  for (const g of groups) g.windows.sort((a, b) => order(a) - order(b))
  return groups
}

const usedPct = w => Math.max(0, Math.min(100, Number(w.used_percent || 0)))

// ── formatting (same rules as vscode-codex-usage) ───────────────────────────
function formatDuration(totalSeconds) {
  if (!Number.isFinite(totalSeconds)) return '?'
  if (totalSeconds <= 0) return '0m'
  const d = Math.floor(totalSeconds / 86400)
  const h = Math.floor((totalSeconds % 86400) / 3600)
  const m = Math.floor((totalSeconds % 3600) / 60)
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

const secondsUntil = iso => (iso ? (new Date(iso).getTime() - Date.now()) / 1000 : NaN)
const shownPct = (w, remaining) => Math.round(remaining ? 100 - usedPct(w) : usedPct(w))

function segment(w, remaining) {
  return `${w.short || w.label} ${shownPct(w, remaining)}% · ${formatDuration(secondsUntil(w.resets_at))}`
}

// Which windows of one model group the status bar shows.
//   both: every window (VS Code Codex-Usage style)
//   5h / week: that window only (falls back to whatever the group has)
//   auto: the 5h window, switching to the weekly window once the weekly window
//         is WARN_AT%+ used and tighter than the 5h window (or exhausted).
const MODES = ['auto', '5h', 'week', 'both']
const kindOf = w => String(w.short || '').split(' ')[0]

function pickWindows(windows, mode) {
  if (mode === 'both' || windows.length <= 1) return windows
  const five = windows.find(w => kindOf(w) === '5h')
  const week = windows.find(w => kindOf(w) === 'Week')
  if (mode === '5h') return [five || week || windows[0]]
  if (mode === 'week') return [week || five || windows[0]]
  if (!five) return [week || windows[0]]
  if (!week) return [five]
  const w = usedPct(week)
  const weekBinds = w >= 100 || (w >= WARN_AT && w > usedPct(five))
  return [weekBinds ? week : five]
}

function chipText(groups, mode, remaining) {
  return groups
    .map(g => `${g.name} ${pickWindows(g.windows, mode).map(w => segment(w, remaining)).join(' | ')}`)
    .join('   ')
}

function color(used) {
  if (used >= ERROR_AT) return 'var(--ui-red,#f14c4c)'
  if (used >= WARN_AT) return 'var(--ui-yellow,#cca700)'
  return 'var(--ui-accent,#0078d4)'
}

function chipStyle(maxUsed) {
  if (maxUsed >= ERROR_AT) return { background: 'color-mix(in srgb, var(--ui-red,#f14c4c) 28%, transparent)' }
  if (maxUsed >= WARN_AT) return { background: 'color-mix(in srgb, var(--ui-yellow,#cca700) 28%, transparent)' }
  return undefined
}

// Small generic "rising arc" glyph (not a vendor logo).
function Glyph() {
  return jsxs('svg', {
    width: 12, height: 12, viewBox: '0 0 16 16', style: { flex: 'none' }, 'aria-hidden': true,
    children: [
      jsx('path', { d: 'M2 13 C 5 3, 11 3, 14 13', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round' }, 'a'),
      jsx('circle', { cx: 8, cy: 5.6, r: 1.6, fill: 'currentColor' }, 'b')
    ]
  })
}

// ── UI ───────────────────────────────────────────────────────────────────────
function Bar({ w, remaining, t }) {
  const used = usedPct(w)
  const pct = shownPct(w, remaining)
  const reset = w.resets_at ? new Date(w.resets_at).toLocaleString() : t('unknown')
  return jsxs('div', {
    className: 'flex flex-col gap-0.5',
    children: [
      jsxs('div', {
        className: 'flex items-baseline justify-between gap-2 text-[0.6875rem]',
        children: [
          jsx('span', { className: 'font-medium', children: w.label }),
          jsx('span', {
            className: 'tabular-nums', style: { color: color(used) },
            children: `${pct}% ${remaining ? t('left') : t('used')}`
          })
        ]
      }),
      jsx('div', {
        className: 'h-1.5 w-full overflow-hidden rounded-full bg-(--ui-stroke-secondary)',
        children: jsx('div', {
          className: 'h-full rounded-full',
          style: { width: `${pct}%`, background: color(used), transition: 'width 400ms ease' }
        })
      }),
      jsx('div', {
        className: 'text-[0.625rem] text-(--ui-text-quaternary)',
        children: `${t('resets')} ${reset} (${formatDuration(secondsUntil(w.resets_at))})`
      })
    ]
  })
}

const muted = text => jsx('div', { className: 'text-[0.6875rem] text-(--ui-text-quaternary)', children: text })

function Chip() {
  const t = usePluginI18n(ID)
  const sessionId = useValue(host.state.focusedSessionId)
  const q = useUsage(sessionId)
  const [remaining, setRemaining] = useState(() => !!(pluginCtx && pluginCtx.storage.get(SHOW_REMAINING_KEY, false)))
  const [mode, setMode] = useState(() => {
    const saved = pluginCtx && pluginCtx.storage.get(MODE_KEY, 'auto')
    return MODES.includes(saved) ? saved : 'auto'
  })
  const [, tick] = useState(0)

  // Re-render every 30 s so the reset countdown keeps moving between fetches.
  useEffect(() => {
    const id = setInterval(() => tick(n => n + 1), 30_000)
    return () => clearInterval(id)
  }, [])

  const row = findRow(q.data)
  const groups = groupWindows(windowsOf(row))
  const all = groups.flatMap(g => g.windows)
  const maxUsed = all.reduce((m, w) => Math.max(m, usedPct(w)), 0)

  let text
  if (!all.length) text = `Antigravity —`
  else text = chipText(groups, mode, remaining)

  let status = null
  if (q.data && !row) status = t('noProvider')
  else if (row && row.authenticated === false) status = t('notSignedIn', row.slug)
  else if (row && !all.length) {
    if (NO_QUOTA.includes(row.slug)) status = t('noQuotaProvider', row.slug)
    // The first model.options call only kicks off the usage refresh, so an
    // empty answer is normal once; say "too old" only after a later fetch.
    else if (row.slug === 'antigravity-oauth' && q.dataUpdateCount > 1) status = t('oauthTooOld')
    else status = t('loading')
  }

  const toggle = () => {
    const next = !remaining
    setRemaining(next)
    try { pluginCtx && pluginCtx.storage.set(SHOW_REMAINING_KEY, next) } catch (_) {}
  }

  const chooseMode = next => {
    setMode(next)
    try { pluginCtx && pluginCtx.storage.set(MODE_KEY, next) } catch (_) {}
  }

  const modeLabel = { auto: t('modeAuto'), '5h': t('mode5h'), week: t('modeWeek'), both: t('modeBoth') }
  const modeSwitch = jsxs('div', {
    className: 'flex flex-col gap-1 border-t border-(--ui-stroke-secondary) pt-2 text-[0.6875rem]',
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsx('span', { className: 'text-(--ui-text-secondary)', children: t('statusBar') }, 'l'),
          jsx('div', {
            className: 'flex overflow-hidden rounded-md border border-(--ui-stroke-secondary)',
            children: MODES.map(m =>
              jsx('button', {
                type: 'button',
                onClick: () => chooseMode(m),
                'aria-pressed': mode === m,
                className: cn(
                  'px-2 py-0.5 transition-colors',
                  mode === m
                    ? 'bg-(--ui-accent) text-white'
                    : 'text-(--ui-text-secondary) hover:bg-(--chrome-action-hover)'
                ),
                children: modeLabel[m]
              }, m)
            )
          }, 's')
        ]
      }, 'r'),
      mode === 'auto' ? jsx('div', { className: 'text-[0.625rem] text-(--ui-text-quaternary)', children: t('modeHint') }, 'h') : null
    ]
  })

  return jsxs(Popover, {
    children: [
      jsx(PopoverTrigger, {
        asChild: true,
        children: jsxs('button', {
          type: 'button',
          title: t('title'),
          onClick: () => haptic('tap'),
          style: chipStyle(maxUsed),
          className: cn(
            'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] tabular-nums whitespace-nowrap transition-colors',
            'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
          ),
          children: [jsx(Glyph, {}, 'g'), jsx('span', { children: text }, 't')]
        })
      }),
      jsx(PopoverContent, {
        side: 'top',
        align: 'end',
        className: 'w-72',
        children: jsxs('div', {
          className: 'flex flex-col gap-3 p-1',
          children: [
            jsx('div', { className: 'text-xs font-semibold', children: 'Antigravity' }),
            status ? muted(status) : null,
            ...groups.map(g =>
              jsxs('div', {
                className: 'flex flex-col gap-1.5',
                children: g.windows.map((w, i) => jsx(Bar, { w, remaining, t }, i))
              }, g.name)
            ),
            modeSwitch,
            jsxs('div', {
              className: 'flex items-center justify-between gap-2 border-t border-(--ui-stroke-secondary) pt-2 text-[0.6875rem]',
              children: [
                jsxs('label', {
                  className: 'flex cursor-pointer items-center gap-1.5 text-(--ui-text-secondary)',
                  children: [
                    jsx('input', { type: 'checkbox', checked: remaining, onChange: toggle }, 'c'),
                    t('showRemaining')
                  ]
                }),
                jsx('button', {
                  type: 'button',
                  className: 'text-(--ui-accent) hover:underline',
                  onClick: () => q.refetch(),
                  children: t('refresh')
                })
              ]
            }),
            muted(q.isFetching ? t('refreshing') : q.isError ? t('failed') : t('auto'))
          ]
        })
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Antigravity Usage',
  register(ctx) {
    pluginCtx = ctx
    ctx.i18n.register(STRINGS)
    // Passed as `data` (no top-level render) so the item keeps its toggleLabel: the status bar's
    // right-click "Show in status bar" menu lists only items that have one.
    const zh = /^zh/i.test((globalThis.navigator && navigator.language) || '')
    ctx.register({
      id: 'chip', area: 'statusBar.right', order: 110,
      data: { id: 'antigravity-usage', toggleLabel: zh ? 'Antigravity 额度' : 'Antigravity quota', render: () => jsx(Chip, {}) }
    })
  }
}
