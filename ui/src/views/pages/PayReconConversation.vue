<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { get, post } from '@/utils/request'
import PayReconEvidenceRow from './PayReconEvidenceRow.vue'
import { formatEvidenceTime, payoutReferences, type BankEvidenceRow, type OriginalStatementRow } from './payreconPresentation'

type Evidence = {
  id:string; record:string; amount_text:string; row:number; source_system:string
  currency?:string; time?:string; reference?:string
}
type Step = { title:string; tool:string; bank_reference:string; facts:Record<string,any>; evidence:Evidence[] }
type Candidate = {
  payout_ids:string[]; eligible_for_review:boolean; actual?:number; expected?:number
  display:{expected:string; actual:string; difference:string}
} & ({kind:'split_deposit'; bank_references:string[]} | {kind?:never; bank_reference:string})
type ExcludedDeposit = {record:string; basis:string; payout_ids:string[]; reference?:string}
type Turn = {
  id:string; question:string; state:string; snapshot:string; issue:string|null; can_retry:boolean
  steps:Step[]; reviews:Record<string,{decision:string; note:string}>
  result:null | { answer:string; candidates:Candidate[]; tool_count:number; seconds:number;
    route?:'fixed'|'dynamic'|'fallback'; model_calls?:number }
}
type Conversation = { conversation_id:string|null; snapshot:string; turns:Turn[]; before:string|null }
type Reply<T> = { data:T }

const props = defineProps<{caseId:string; version:number; caseState:string; hasPayout:boolean}>()
const emit = defineEmits<{
  reviewed:[]
  evidence:[summary:{caseId:string;rows:BankEvidenceRow[];ambiguous:boolean}]
}>()
const base = computed(() => '/payrecon/cases/'+encodeURIComponent(props.caseId))
const endpoint = computed(() => base.value+'/conversation')
const conversation = ref<Conversation>()
const earlier = ref<Turn[]>([])
const before = ref<string|null>(null)
const draft = ref('')
const busy = ref(false)
const error = ref('')
const selected = ref<{id:string; row:OriginalStatementRow}>()
const reviewNotes = ref<Record<string,string>>({})
const sourceNames:Record<string,string> = {bank:'银行账单',channel:'渠道账单',merchant:'商户流水'}
const labels:Record<string,string> = {
  QUEUED:'等待调查',RUNNING:'正在查询',SYNC_PENDING:'正在写入 OpenAgent 会话',
  COMPLETE:'已调查',PARTIAL:'部分证据',FAILED:'调查中断'
}
const suggestions = computed(() => [
  ...(props.hasPayout ? [{label:'是否存在分笔到账？',question:'是否存在分笔到账？'}] : []),
  {label:'是否存在多笔流水组合？',question:props.hasPayout
    ? '这笔出款是否可以由多笔银行流水组成，例如分笔到账？' : '是否存在多笔流水组合？'},
  {label:'哪些流水已经被其他出款占用？',question:props.hasPayout
    ? '核查分笔到账时，哪些银行流水已经被其他出款占用？' : '哪些流水已经被其他出款占用？'},
  {label:'还有哪些账单需要补充？',question:'还有哪些账单需要补充？'},
  {label:'这笔出款有没有可能和另一笔合并到账？',question:'这笔出款有没有可能和另一笔合并到账？'},
  {label:'这次调查查了哪几天的银行账单？',question:'这次调查查了哪几天的银行账单？'},
])
const turns = computed(() => [...earlier.value,...(conversation.value?.turns || [])])
const pending = computed(() => conversation.value?.turns.some(turn =>
  ['QUEUED','RUNNING','SYNC_PENDING'].includes(turn.state)) ?? false)
let timer:ReturnType<typeof setInterval>
let loadNumber = 0
let loading = false
let submission:{query:string; snapshot:string; request_id:string} | null = null

async function load() {
  const request = ++loadNumber
  const reply = (await get<Reply<Conversation>>(endpoint.value)).data
  if (request !== loadNumber) return
  conversation.value = reply
  if (!earlier.value.length) before.value = reply.before
}

async function action(fn:()=>Promise<void>) {
  busy.value=true
  error.value=''
  try { await fn() } catch(e) { error.value=e instanceof Error ? e.message : String(e) }
  finally { busy.value=false }
}

function older() {
  if (!before.value) return
  const cursor=before.value
  void action(async()=>{
    const reply=(await get<Reply<Conversation>>(endpoint.value+'?before='+encodeURIComponent(cursor))).data
    earlier.value=[...reply.turns,...earlier.value]
    before.value=reply.before
  })
}

function ask() {
  const question=draft.value.trim()
  const snapshot=conversation.value?.snapshot
  if (!question || !snapshot || pending.value) return
  if (!submission || submission.query!==question || submission.snapshot!==snapshot) {
    submission={query:question,snapshot,request_id:crypto.randomUUID()}
  }
  const body=submission
  void action(async()=>{
    const response=(await post<Reply<{delivery_pending:boolean}>>(endpoint.value+'/turns',{body})).data
    draft.value=''
    submission=null
    await load()
    if(response.delivery_pending) error.value='问题已保存。任务暂未送达，可重试。'
  })
}

function retry(turn:Turn) {
  void action(async()=>{
    const response=(await post<Reply<{delivery_pending:boolean}>>(endpoint.value+'/turns/'+turn.id+'/retry',{})).data
    await load()
    if(response.delivery_pending) error.value='任务暂未送达，请稍后重试。'
  })
}

function showEvidence(item:Evidence) {
  void action(async()=>{
    const row=(await get<Reply<OriginalStatementRow>>(base.value+'/evidence/'+encodeURIComponent(item.id))).data
    selected.value={id:item.id,row}
  })
}

function reviewKey(turn:Turn,index:number) { return turn.id+':'+index }

function candidateReview(turn:Turn,index:number,decision:'ACCEPT'|'REJECT') {
  const key=reviewKey(turn,index)
  const note=reviewNotes.value[key]?.trim()
  if (!note || turn.snapshot!==conversation.value?.snapshot) return
  void action(async()=>{
    await post(endpoint.value+'/candidates/'+turn.id+'/'+index+'/review',{body:{version:props.version,decision,note}})
    reviewNotes.value[key]=''
    await load()
    emit('reviewed')
  })
}

function mayReview(turn:Turn) {
  return turn.snapshot===conversation.value?.snapshot
    && !['INVESTIGATING','CONFIRMED','RESOLVED','FALSE_POSITIVE'].includes(props.caseState)
}

function coverageLine(step:Step) {
  const {scope,missing}=step.facts
  const range=scope.from+' 至 '+scope.to
  if (!missing.length) return range+' · 已登记覆盖'
  return range+' · 待补 '+missing.map((span:{from:string;to:string})=>
    span.from===span.to ? span.from : span.from+' 至 '+span.to).join('、')
}

function exclusionBasis(item:ExcludedDeposit) {
  if (item.basis==='human_match') return '财务已确认归属于出款 '+item.payout_ids.join('、')
  if (item.basis==='snapshot_match') return '该流水已归属于另一笔出款 '+item.payout_ids.join('、')
  if (item.basis==='different_batch') return '结算批次号不同 '+(item.reference || '')
  return '银行出款引用需另行核对 '+(item.reference || '')
}

function candidateReferences(candidate:Candidate) {
  return candidate.kind==='split_deposit' ? candidate.bank_references : [candidate.bank_reference]
}

function ambiguousCandidates(turn:Turn) {
  return (turn.result?.candidates || []).filter(candidate =>
    candidate.kind==='split_deposit' || (candidate.actual!=null && candidate.actual===candidate.expected)).length>1
}

const evidenceByTurn = computed(() => new Map(turns.value.map(turn => {
  const bank = new Map<string,Evidence>()
  const excluded = new Map<string,ExcludedDeposit>()
  for (const step of turn.steps) {
    for (const item of step.evidence) if (item.source_system==='bank') bank.set(item.record,item)
    for (const item of (step.facts.excluded || []) as ExcludedDeposit[]) excluded.set(item.record,item)
  }
  return [turn.id,{bank,excluded:[...excluded.values()]}] as const
})))

const latestEvidence = computed(() => {
  const current = [...(conversation.value?.turns || [])].reverse().find(turn => {
    const evidence=evidenceByTurn.value.get(turn.id)
    return turn.snapshot===conversation.value?.snapshot && (evidence?.bank.size || evidence?.excluded.length)
  })
  const summary = current ? evidenceByTurn.value.get(current.id) : undefined
  const rows = new Map<string,BankEvidenceRow>()
  for (const item of summary?.bank.values() || []) {
    rows.set(item.record,{evidenceId:item.id,reference:item.record,amountText:item.amount_text,
      currency:item.currency,time:item.time,payouts:payoutReferences(item.reference),state:'observed'})
  }
  if (current) {
    for (const [index,candidate] of (current.result?.candidates || []).entries()) {
      const review = current.reviews[String(index)]
      if (review?.decision==='REJECT') continue
      for (const ref of candidateReferences(candidate)) {
        const row=rows.get(ref)
        if (row) {
          row.payouts=[...new Set([...row.payouts,...candidate.payout_ids])]
          if (review?.decision==='ACCEPT') row.state='confirmed'
          else if (row.state!=='confirmed') row.state='candidate'
        }
      }
    }
  }
  for (const item of summary?.excluded || []) {
    const row=rows.get(item.record)
    rows.set(item.record,{
      ...row,reference:item.record,amountText:row?.amountText || '—',
      payouts:item.payout_ids,state:'excluded',reason:exclusionBasis(item),
    })
  }
  return {caseId:props.caseId,rows:[...rows.values()],ambiguous:current ? ambiguousCandidates(current) : false}
})

watch(latestEvidence,summary=>emit('evidence',summary),{immediate:true})

onMounted(()=>{
  void action(load)
  timer=setInterval(async()=>{
    if (!pending.value || busy.value || loading) return
    loading=true
    try { await load() } catch(e) { error.value=e instanceof Error?e.message:String(e) }
    finally { loading=false }
  },1800)
})
watch(()=>props.version,()=>{ if(!busy.value)void action(load) })
onUnmounted(()=>{clearInterval(timer);loadNumber++})
</script>

<template>
  <section class="pr-panel pr-section pr-ai" aria-label="AI 智能协查">
    <header class="pr-ai-heading">
      <h2><icon-robot aria-hidden="true" /> AI 智能协查</h2>
      <span class="pr-muted">PayRecon AI 助手</span>
    </header>

    <a-alert v-if="error" type="error" show-icon role="alert">{{ error }}</a-alert>

    <form class="pr-composer" @submit.prevent="ask">
      <div class="pr-suggestions" aria-label="快捷问题">
        <button v-for="example in suggestions" :key="example.label" type="button" :disabled="busy || pending"
          @click="draft=example.question">{{ example.label }}</button>
      </div>
      <div class="pr-composer-controls">
        <label class="pr-field">
          <span class="sr-only">工单追问</span>
          <textarea v-model="draft" rows="2" maxlength="600" placeholder="输入要核查的问题" />
        </label>
        <a-button html-type="submit" type="primary" :disabled="busy || pending || !draft.trim() || !conversation">
          <template #icon><icon-send aria-hidden="true" /></template>
          {{ pending ? '调查进行中' : '发送追问' }}
        </a-button>
      </div>
    </form>

    <a-button v-if="before" type="text" size="small" :disabled="busy" @click="older">查看更早的追问</a-button>

    <article v-for="turn in turns" :key="turn.id" class="pr-turn">
      <header class="pr-turn-heading">
        <strong>{{ turn.question }}</strong>
        <span :class="['pr-tag',turn.state==='FAILED' ? 'is-danger' :
          ambiguousCandidates(turn) || turn.state==='PARTIAL' ? 'is-warning' : turn.state==='COMPLETE' ? 'is-success' : 'is-info']">
          {{ ambiguousCandidates(turn) ? '待人工核查' : labels[turn.state] || turn.state }}
        </span>
      </header>
      <p v-if="turn.snapshot!==conversation?.snapshot" class="pr-turn-meta">使用历史快照 · {{ turn.snapshot.slice(0,8) }}</p>
      <p v-if="turn.result?.route" class="pr-turn-meta">
        {{ turn.result.route==='fixed' ? '规则查账 · 未调用模型'
          : turn.result.route==='fallback' ? '部分核查 · 需继续调查'
          : 'Agent 协查 · '+(turn.result.model_calls ?? 0)+' 次模型调用' }}
      </p>
      <p v-if="turn.result" class="pr-ai-answer">{{ turn.result.answer }}</p>
      <p v-else-if="turn.issue==='message_sync_pending'" class="pr-muted">工具结果已保存，会话记录待同步。</p>
      <p v-else-if="turn.state==='FAILED'" class="pr-muted">本轮调查中断，已取得的凭证仍可查看。</p>
      <p v-else-if="turn.state==='RUNNING'" class="pr-muted" role="status">正在执行账务查询。刷新后仍可查看进度。</p>
      <a-button v-if="turn.can_retry" type="outline" size="small" :disabled="busy" @click="retry(turn)">重试本轮</a-button>

      <section v-if="turn.result?.candidates.length" class="pr-candidate-section" aria-label="候选证据">
        <h3>候选证据</h3>
        <a-alert v-if="ambiguousCandidates(turn)" type="warning" show-icon>
          存在多个金额相符的候选组合，资金归属不唯一。
        </a-alert>
        <div class="pr-candidate-grid">
          <article v-for="(candidate,index) in turn.result.candidates" :key="index" class="pr-candidate">
            <header class="pr-between">
              <h4>{{ candidate.kind==='split_deposit' ? '候选组合 '+(index+1) : '匹配候选 '+(index+1) }}</h4>
              <span v-if="turn.reviews[String(index)]" :class="['pr-tag',turn.reviews[String(index)]?.decision==='ACCEPT' ? 'is-success' : 'is-neutral']">
                {{ turn.reviews[String(index)]?.decision==='ACCEPT' ? '财务已确认' : '财务已排除' }}
              </span>
              <span v-else class="pr-tag is-warning">{{ candidate.eligible_for_review ? '待人工确认' : '待人工核查' }}</span>
            </header>
            <p class="pr-muted">候选对应出款 {{ candidate.payout_ids.join('、') }}</p>
            <ul class="pr-candidate-lines">
              <li v-for="reference in candidateReferences(candidate)" :key="reference">
                <span>{{ reference }}</span>
                <small v-if="evidenceByTurn.get(turn.id)?.bank.get(reference)?.time" class="pr-muted">
                  {{ formatEvidenceTime(evidenceByTurn.get(turn.id)?.bank.get(reference)?.time) }}
                </small>
                <span class="pr-numeric">{{ evidenceByTurn.get(turn.id)?.bank.get(reference)?.amount_text ||
                  (candidate.kind==='split_deposit' ? '—' : candidate.display.actual) }}</span>
              </li>
            </ul>
            <div class="pr-candidate-total"><span>合计</span><strong class="pr-numeric">{{ candidate.display.actual }}</strong></div>
            <p class="pr-muted">应计 {{ candidate.display.expected }} · 差额 {{ candidate.display.difference }}</p>
            <p v-if="turn.reviews[String(index)]" class="pr-review-note">{{ turn.reviews[String(index)]?.note }}</p>
            <details v-else-if="mayReview(turn)" class="pr-disclosure" :open="candidate.eligible_for_review || undefined">
              <summary>人工复核此候选 <icon-down aria-hidden="true" /></summary>
              <div class="pr-disclosure-body">
                <p v-if="!candidate.eligible_for_review" class="pr-muted">请核查原始凭证、补充证据或排除候选。</p>
                <label class="pr-field">
                  候选复核依据
                  <textarea v-model="reviewNotes[reviewKey(turn,index)]" rows="2" maxlength="1500"
                    placeholder="记录用于确认或排除这组流水的凭证。" />
                </label>
                <div class="pr-actions">
                  <a-button v-if="candidate.eligible_for_review" type="primary" size="small"
                    :disabled="busy || !reviewNotes[reviewKey(turn,index)]?.trim()" @click="candidateReview(turn,index,'ACCEPT')">确认匹配</a-button>
                  <a-button type="outline" size="small" :disabled="busy || !reviewNotes[reviewKey(turn,index)]?.trim()"
                    @click="candidateReview(turn,index,'REJECT')">排除候选</a-button>
                </div>
              </div>
            </details>
          </article>
        </div>
      </section>

      <section v-if="evidenceByTurn.get(turn.id)?.excluded.length" class="pr-candidate-section" aria-label="已排除流水">
        <h3>已排除流水</h3>
        <article v-for="item in evidenceByTurn.get(turn.id)?.excluded" :key="item.record" class="pr-excluded-row">
          <div class="pr-between">
            <strong>银行流水 {{ item.record }}</strong>
            <div class="pr-actions">
              <span class="pr-numeric">{{ evidenceByTurn.get(turn.id)?.bank.get(item.record)?.amount_text || '—' }}</span>
              <span class="pr-tag is-neutral">已排除</span>
            </div>
          </div>
          <p class="pr-muted">{{ exclusionBasis(item) }}</p>
        </article>
      </section>

      <details v-if="turn.steps.length" class="pr-disclosure pr-tool-list">
        <summary><span><icon-list aria-hidden="true" /> 查看调查过程与原始凭证</span><icon-down aria-hidden="true" /></summary>
        <div class="pr-disclosure-body">
          <p class="pr-muted">批次 {{ turn.snapshot.slice(0,8) }} · {{ turn.steps.length }} 次工具查询</p>
          <div v-for="(step,index) in turn.steps" :key="index" class="pr-tool-step">
            <h4>{{ step.title }}</h4>
            <p v-if="step.tool==='check_statement_coverage'">{{ coverageLine(step) }}</p>
            <p v-if="step.bank_reference">银行凭证 {{ step.bank_reference }}</p>
            <p v-if="step.tool==='lookup_payout_group'">
              找到 {{ step.facts.groups?.length || 0 }} 组出款候选<span v-if="step.facts.link_basis==='shared_settlement_batch'"> · 账单批次号与渠道出款一致</span>
            </p>
            <p v-if="step.tool==='find_split_deposits' && step.facts.from && !step.facts.reason">
              查询区间 {{ formatEvidenceTime(step.facts.from) }} 至 {{ formatEvidenceTime(step.facts.to) }}
            </p>
            <ul v-if="step.facts.excluded?.length" class="pr-facts">
              <li v-for="item in step.facts.excluded" :key="item.record">排除 {{ item.record }} · {{ exclusionBasis(item) }}</li>
            </ul>
            <ul v-if="step.facts.links?.length" class="pr-facts">
              <li v-for="link in step.facts.links" :key="link.bank_reference+link.payout">{{ link.bank_reference }} 已关联 {{ link.payout }}</li>
            </ul>
            <div v-for="record in step.evidence" :key="record.id" class="pr-tool-record">
              <button type="button" class="pr-link-button" :disabled="busy"
                :aria-expanded="selected?.id===record.id" @click="showEvidence(record)">
                {{ sourceNames[record.source_system] || record.source_system }} · {{ record.record }} · {{ record.amount_text }} · 第 {{ record.row }} 行
              </button>
              <PayReconEvidenceRow v-if="selected?.id===record.id" :row="selected.row" />
            </div>
            <details class="pr-disclosure">
              <summary>工具结果字段 <icon-down aria-hidden="true" /></summary>
              <div class="pr-disclosure-body"><pre class="pr-code">{{ JSON.stringify(step.facts,null,2) }}</pre></div>
            </details>
          </div>
        </div>
      </details>
    </article>
  </section>
</template>
