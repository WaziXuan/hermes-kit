/**
 * hydrogen-effort-filter — show only the reasoning efforts that really exist for
 * "Gemini 4 Hydrogen" (low / medium / high / xhigh).
 *
 * Hermes Desktop's effort menu is a fixed list (minimal … xhigh, sometimes max/ultra)
 * because the gateway deliberately does not forward per-model effort lists. With the
 * local antigravity-oauth patch (ANTIGRAVITY_VARIANT_FAMILIES=gemini-4-hydrogen) the
 * single Hydrogen model maps efforts to its native -low/-medium/-high/-xhigh variants,
 * so Minimal / Max / Ultra are just aliases. While the composer's model is Hydrogen,
 * this plugin hides those items in the open effort menu. Other models are untouched.
 * Pure DOM: no network, no settings, no credentials.
 */

const ID = 'hydrogen-effort-filter'
const HIDE = new Set(['minimal', 'max', 'ultra', '最小', '最高', '超高', '最小值'])
const EFFORT_TITLES = ['effort', '推理强度', '推理強度']
const MODEL_RE = /gemini[\s-]*4[\s-]*hydrogen/i
const MARK = 'data-hydrogen-effort-hidden'

let observer = null
let scheduled = false

function hydrogenSelected() {
  // The composer's effort pill sits next to the model pill; look in the same toolbar.
  const pill = document.querySelector('[data-testid="reasoning-pill"]')
  const scope = pill?.closest('form, footer, [class*="composer"]')?.parentElement || document.body
  for (const el of scope.querySelectorAll('button, [role="combobox"]')) {
    const text = (el.textContent || '') + ' ' + (el.getAttribute('aria-label') || '')
    if (MODEL_RE.test(text) && !/\b(low|medium|high|xhigh)\b/i.test(text.replace(MODEL_RE, ''))) return true
  }
  return false
}

function itemFor(leaf, root) {
  return leaf.closest('[role^="menuitem"], [role="option"], [role="radio"], li, button, label') || leaf
}

function popoverRoots() {
  return document.querySelectorAll(
    '[data-radix-popper-content-wrapper], [role="menu"], [role="dialog"], [role="listbox"]'
  )
}

function isEffortMenu(root) {
  const text = (root.textContent || '').toLowerCase()
  return EFFORT_TITLES.some(t => text.includes(t.toLowerCase())) || text.includes('extra high') || text.includes('极高')
}

function apply() {
  scheduled = false
  const active = hydrogenSelected()
  for (const root of popoverRoots()) {
    if (!isEffortMenu(root)) continue
    const leaves = root.querySelectorAll('span, div, p, button, label, [role^="menuitem"], [role="option"]')
    for (const leaf of leaves) {
      if (leaf.children.length > 0 && leaf.childElementCount !== 0 && leaf.textContent.trim().length > 12) continue
      const word = (leaf.textContent || '').trim().toLowerCase()
      if (!HIDE.has(word)) continue
      const item = itemFor(leaf, root)
      if (!root.contains(item) || item === root) continue
      if (active) {
        if (item.getAttribute(MARK) !== '1') {
          item.setAttribute(MARK, '1')
          item.style.display = 'none'
        }
      } else if (item.getAttribute(MARK) === '1') {
        item.removeAttribute(MARK)
        item.style.display = ''
      }
    }
  }
}

function schedule() {
  if (scheduled) return
  scheduled = true
  requestAnimationFrame(apply)
}

export default {
  id: ID,
  name: 'Hydrogen Effort Filter',
  register(ctx) {
    if (observer) observer.disconnect()
    observer = new MutationObserver(schedule)
    observer.observe(document.body, { childList: true, subtree: true, characterData: true })
    schedule()
    ctx?.onDispose?.(() => observer?.disconnect())
  }
}
