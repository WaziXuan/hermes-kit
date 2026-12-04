/**
 * codebuddy-rates — each CodeBuddy / WorkBuddy model's credit rate ("×0.11") as a badge in Hermes
 * Desktop's model picker, through the picker's own `modelMenu.row` decorator (no DOM patching).
 *
 * RATES below is written by hermes-kit: by the WorkBuddy provider each time it refreshes the plan's
 * catalog from your account pool (pool/wb_pool.py GET /v2/models), and by bootstrap.ps1. Reload Desktop
 * to pick up a new table. No network, no settings, no credentials.
 */

const ID = 'codebuddy-rates'
const RATES = /*__RATES__*/{}
const PROVIDERS = new Set(['workbuddy', 'codebuddy', 'wb', 'cbc', 'workbuddy-pool', 'codebuddy-cli'])

function slugOf(provider) {
  if (!provider) return ''
  if (typeof provider === 'string') return provider.toLowerCase()
  return String(provider.slug || provider.id || provider.name || '').toLowerCase()
}

function modelOf(model) {
  if (!model) return ''
  if (typeof model === 'string') return model
  return String(model.id || model.model || model.name || '')
}

export default {
  id: ID,
  name: 'CodeBuddy Credit Rates',
  register(ctx) {
    ctx.register({
      id: 'rates',
      area: 'modelMenu.row',
      data: {
        decorate({ model, provider }) {
          if (!PROVIDERS.has(slugOf(provider))) return {}
          const rate = RATES[modelOf(model)]
          return rate ? { badge: rate } : {}
        }
      }
    })
  }
}
