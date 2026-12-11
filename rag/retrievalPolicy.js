'use strict'

const crypto = require('crypto')
const policy = require('./retrievalRules.json')
const { domainTerms } = require('./expertRules.json')
const { expandBilingualQuery, termAppears, uniqueTerms } = require('./bilingualQuery')
const { RELATION_TYPE_SET } = require('./domainGraphSchema')

// Exclude only explicit topic exclusions. Negative outcomes such as
// "不稳定" and "cannot remove arsenic" remain valid retrieval intentions.
function queryScope(original) {
  const exclusions = []
  const query = original.replace(/(^|[，,。;；！？?!\n])\s*((?:不讨论|不考虑|无需讨论|不要检索|不包括|do not discuss|do not search for|without considering)\s*[^，,。;；！？?!\n]+)/gi,
    (_, boundary, clause) => { exclusions.push(clause.trim()); return boundary })
  return { query: query.trim(), exclusions }
}

function validateRetrievalPolicy(value) {
  const ids = new Set()
  if (!value.version || !Array.isArray(value.domainTerms) || value.domainTerms.some(term => typeof term !== 'string' || !term.trim()) ||
      !Array.isArray(value.rules) || !value.rules.length ||
      !Number.isInteger(value.limits?.maxRules) || value.limits.maxRules < 1 || value.limits.maxRules > 6 ||
      !Number.isInteger(value.limits.maxFocusTerms) || value.limits.maxFocusTerms < 1 || value.limits.maxFocusTerms > 12 ||
      !Number.isInteger(value.limits.maxRelations) || value.limits.maxRelations < 1 || value.limits.maxRelations > 12) throw new Error('检索规则预算无效')
  for (const rule of value.rules) {
    if (!/^RET-AS-\d{3}$/.test(rule.id) || ids.has(rule.id) || !rule.title ||
        !Number.isInteger(rule.priority) || rule.priority < 0 || rule.priority > 100 ||
        !Array.isArray(rule.keywords) || !rule.keywords.length ||
        rule.keywords.some(term => typeof term !== 'string' || !term.trim()) ||
        !['zh','en'].every(language => Array.isArray(rule.knowledge?.[language]) && rule.knowledge[language].length && rule.knowledge[language].length <= 2 &&
          rule.knowledge[language].every(term => typeof term === 'string' && term.trim() && term.length <= 100)) ||
        !Array.isArray(rule.graph?.relations) || rule.graph.relations.length > 3 || rule.graph.relations.some(type => !RELATION_TYPE_SET.has(type))) throw new Error(`检索规则配置无效: ${rule.id}`)
    ids.add(rule.id)
  }
  return true
}

validateRetrievalPolicy(policy)

// Separate from answer-rule selection and its context/character budget.
function buildRetrievalPlan(query, { enabled = true } = {}) {
  const original = String(query || '').trim()
  const normalized = original.normalize('NFKC').toLowerCase()
  const scope = queryScope(original)
  const selectionText = scope.query.normalize('NFKC').toLowerCase()
  const language = /[\u3400-\u9fff]/.test(original) ? 'zh' : 'en'
  const bilingual = expandBilingualQuery(enabled ? scope.query : original)
  const applicable = enabled && [...domainTerms, ...policy.domainTerms].some(term => termAppears(selectionText, term))
  const ranked = applicable ? policy.rules.map(rule => {
    const terms = uniqueTerms(rule.keywords.filter(term => termAppears(selectionText, term)), 100)
    const keywords = terms.filter(term => !terms.some(other => other.length > term.length && other.toLowerCase().includes(term.toLowerCase())))
    return { rule, keywords, score: keywords.length ? rule.priority + Math.min(keywords.length, 3) * 10 : 0 }
  }).filter(item => item.score > 0).sort((a, b) => b.score - a.score || a.rule.id.localeCompare(b.rule.id)) : []
  const selected = ranked.slice(0, policy.limits.maxRules)
  const matched = selected.map(item => item.rule)
  // Round-robin preserves coverage of each selected intention within the budget.
  const focusTerms = uniqueTerms([0, 1].flatMap(index => matched.map(rule => rule.knowledge[language][index]).filter(Boolean)), policy.limits.maxFocusTerms)
    .filter(term => !termAppears(normalized, term))
  const preferredRelations = uniqueTerms([0, 1, 2].flatMap(index => matched.map(rule => rule.graph.relations[index]).filter(Boolean)), policy.limits.maxRelations)
    .filter(type => RELATION_TYPE_SET.has(type))
  // Keep the original as the first recall stream. Fit whole focus terms and
  // bilingual aliases into the upstream API's 1000-character query budget.
  const additions = uniqueTerms([...focusTerms, ...bilingual.terms])
    .filter(term => !termAppears(normalized, term))
  let expanded = original
  const usedFocusTerms = []
  for (const term of additions) {
    const candidate = `${expanded}\n${term}`
    if (candidate.length > 1000) continue
    expanded = candidate
    if (focusTerms.includes(term)) usedFocusTerms.push(term)
  }
  const queries = matched.length
    ? uniqueTerms([original, expanded], 2)
    : uniqueTerms([original, ...bilingual.queries.slice(1)].map(value => value.slice(0, 1000)), 2)
  return {
    metadata: {
      type: 'retrieval', version: policy.version, language,
      sourceHash: crypto.createHash('sha256').update(JSON.stringify({ policy, domainTerms })).digest('hex'),
      enabled, status: !enabled ? 'disabled' : matched.length ? 'applied' : 'not_applicable',
      ruleIds: matched.map(rule => rule.id),
      matchedRules: selected.map(({ rule, score, keywords }) => ({ id: rule.id, title: rule.title, score, keywords })),
      omittedRuleIds: ranked.slice(policy.limits.maxRules).map(item => item.rule.id),
      exclusions: enabled ? scope.exclusions : [],
      focusBudgetExceeded: focusTerms.length > usedFocusTerms.length
    },
    knowledge: { queries, focusTerms: usedFocusTerms },
    graph: { preferredRelations, query: enabled ? scope.query : original, exclusions: enabled ? scope.exclusions : [] }
  }
}

module.exports = { buildRetrievalPlan, validateRetrievalPolicy }
