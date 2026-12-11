const { buildRetrievalPlan } = require('./rag/retrievalPolicy')
const { applyExpertPolicy } = require('./rag/expertPolicy')
const { buildContext } = require('./rag/hybridEvidence')
const { evaluate } = require('./evaluation/ragEvaluation')

const question = 'Where does arsenic in copper smelting dust report during oxidative leaching?'
const plan = buildRetrievalPlan(question)
const evidence = {
  evaluationId: 'synthetic-1',
  title: 'Synthetic example',
  content: 'In this illustrative record, arsenic reports to the leach solution.'
}
const settings = { context: { maxTokens: 2000 }, graph: { contextMaxTokens: 800 } }
const context = buildContext([evidence], [], settings, question)
const prompt = applyExpertPolicy([
  { role: 'system', content: 'Use the supplied evidence.\n' + context },
  { role: 'user', content: question }
])
const scores = evaluate({
  k: 10,
  results: [evidence],
  testCase: { referencesComplete: true, references: [{ id: evidence.evaluationId, grade: 2 }] }
})
console.log(JSON.stringify({ plan, messages: prompt.messages, scores }, null, 2))
