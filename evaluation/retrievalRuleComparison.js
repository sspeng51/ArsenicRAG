'use strict'

const { isDeepStrictEqual } = require('node:util')
const { assessment } = require('./ragEvaluation')

function validateRulePair(run, peer) {
  const invalid = message => { throw Object.assign(new Error(message), { status: 400 }) }
  if (run._id === peer._id || run.query !== peer.query || run.k !== peer.k ||
      !run.batchId || run.batchId !== peer.batchId ||
      !['knowledge','graph'].includes(run.retrievalMode) || peer.retrievalMode !== run.retrievalMode ||
      (run.retrievalMode === 'knowledge' && (!run.knowledgeBase?.id || run.knowledgeBase.id !== peer.knowledgeBase?.id)) ||
      typeof run.retrievalRulesEnabled !== 'boolean' ||
      typeof peer.retrievalRulesEnabled !== 'boolean' ||
      run.retrievalRulesEnabled !== !peer.retrievalRulesEnabled) {
    invalid('对照须为同批次、同问题、同知识库、同K下有规则和无规则的两条记录')
  }
  const policies = [run, peer].map(item => item.sourceInfo?.retrievalRules?.metadata)
  if (policies.some((policy, index) => !policy?.sourceHash || policy.enabled !== [run, peer][index].retrievalRulesEnabled) ||
      policies[0].sourceHash !== policies[1].sourceHash || policies[0].version !== policies[1].version) {
    invalid('两组检索规则版本不一致或云函数未确认开关，请重新检索')
  }
  if (!assessment(run).eligible || !assessment(peer).eligible) invalid('两组检索须均成功且完整后才能联合评分')
  if (assessment(run).rerankMode !== assessment(peer).rerankMode ||
      !run.effectiveConfig || !isDeepStrictEqual(run.effectiveConfig, peer.effectiveConfig)) {
    invalid('两组检索配置或实际重排状态不同，请使用相同配置重新检索')
  }
  const standard = item => ({
    references: item.testCase?.references || [],
    referencesComplete: item.testCase?.referencesComplete === true,
    noAnswer: item.testCase?.noAnswer ?? null
  })
  if (!isDeepStrictEqual(standard(run), standard(peer))) invalid('同库两组须使用相同的人工参考标准')
}

function pairedAssessmentItems(run, peer) {
  // Preserve every Top-K result before filling the rest of the bounded pool.
  const items = [...run.results, ...peer.results, ...(run.retrievalMode === 'graph' ? run.graphCandidatePool || [] : run.candidates || []), ...(peer.retrievalMode === 'graph' ? peer.graphCandidatePool || [] : peer.candidates || [])]
  return [...new Map(items.map(item => [item.evaluationId, item])).values()]
    .slice(0, 40).sort((a, b) => a.evaluationId.localeCompare(b.evaluationId))
}

function hasJointJudge(run, peer) {
  const id = run.judge?.referencePool?.id
  return Boolean(id && id === peer.judge?.referencePool?.id &&
    [run, peer].every(item => item.judgeAttempt?.status === 'succeeded' &&
      item.judge?.comparisonRunIds?.includes(run._id) && item.judge?.comparisonRunIds?.includes(peer._id)))
}

module.exports = { validateRulePair, pairedAssessmentItems, hasJointJudge }
