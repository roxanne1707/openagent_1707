<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { get, post } from '@/utils/request'

type RawRow = { name:string; row:number; values:Record<string,string> }
type Evidence = { id:string; record:string; amount_text:string; row:number; source_system:string }
type Step = { title:string; tool:string; bank_reference:string; facts:Record<string,any>; evidence:Evidence[] }
type Candidate = {
  payout_ids:string[]; eligible_for_review:boolean
  display:{expected:string; actual:string; difference:string}
} & ({kind:'split_deposit'; bank_references:string[]} | {kind?:never; bank_reference:string})
type ExcludedDeposit = {record:string; basis:string; payout_ids:string[]; reference?:string}
type Turn = {
  id:string; question:string; state:string; snapshot:string; issue:string|null; can_retry:boolean
  steps:Step[]; reviews:Record<string,{decision:string; note:string}>
  result:null | { answer:string; candidates:Candidate[]; tool_count:number; seconds:number }
}
type Conversation = { conversation_id:string|null; snapshot:string; turns:Turn[]; before:string|null }
type Reply<T> = { data:T }

const props = defineProps<{caseId:string; version:number; caseState:string; hasPayout:boolean}>()
const emit = defineEmits<{reviewed:[]}>()
const base = computed(() => '/payrecon/cases/'+encodeURIComponent(props.caseId))
const endpoint = computed(() => base.value+'/conversation')
const conversation = ref<Conversation>()
const earlier = ref<Turn[]>([])
const before = ref<string|null>(null)
const draft = ref('')
const busy = ref(false)
const error = ref('')
const selected = ref<{id:string; row:RawRow}>()
const reviewNotes = ref<Record<string,string>>({})
const sourceNames:Record<string,string> = {bank:'银行账单',channel:'渠道账单',merchant:'商户流水'}
const labels:Record<string,string> = {
  QUEUED:'等待调查',RUNNING:'正在查询',SYNC_PENDING:'正在写入 OpenAgent 会话',
  COMPLETE:'已调查',PARTIAL:'部分证据',FAILED:'调查中断'
}
const suggestions = computed(() => [
  '这笔出款有没有可能和另一笔合并到账？',
  ...(props.hasPayout ? ['这笔出款是否分笔到账？'] : []),
  '这次调查查了哪几天的银行账单？',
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
    const row=(await get<Reply<RawRow>>(base.value+'/evidence/'+encodeURIComponent(item.id))).data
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

const queryClock = new Intl.DateTimeFormat('zh-CN',{dateStyle:'short',timeStyle:'short'})

function exclusionBasis(item:ExcludedDeposit) {
  if (item.basis==='human_match') return '财务已确认归属 '+item.payout_ids.join('、')
  if (item.basis==='snapshot_match') return '批次已关联出款 '+item.payout_ids.join('、')
  if (item.basis==='different_batch') return '结算批次号不同 '+item.reference
  return '银行出款引用需另行核对 '+item.reference
}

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
  <section class="followup" aria-label="OpenAgent 工单追问">
    <header class="followup-header">
      <div>
        <h3>向 OpenAgent 追问</h3>
        <p>直接查当前工单的银行账单、出款和凭证。</p>
      </div>
      <small v-if="conversation">当前快照 {{conversation.snapshot.slice(0,8)}}</small>
    </header>
    <a-alert v-if="error" type="error" show-icon role="alert">{{error}}</a-alert>
    <a-button v-if="before" type="text" size="small" class="rounded-lg" :disabled="busy" @click="older">查看更早的追问</a-button>

    <article v-for="turn in turns" :key="turn.id" class="turn">
      <div class="user-message"><b>你</b><p>{{turn.question}}</p></div>
      <div class="agent-message">
        <div class="message-header">
          <div class="agent-name">
            <a-avatar :size="28" class="shrink-0 bg-blue-700" aria-hidden="true">OpenAgent</a-avatar>
            <b>OpenAgent</b>
          </div>
          <small>{{labels[turn.state]}} · 批次 {{turn.snapshot.slice(0,8)}}</small>
        </div>
        <p v-if="turn.snapshot!==conversation?.snapshot" class="historical">这轮使用的是历史快照。</p>
        <p v-if="turn.result" class="answer">{{turn.result.answer}}</p>
        <p v-else-if="turn.issue==='message_sync_pending'">工具结果已保存，会话记录待同步。</p>
        <p v-else-if="turn.state==='FAILED'">本轮调查中断，已取得的凭证仍可查看。</p>
        <p v-else-if="turn.state==='RUNNING'" role="status">正在执行账务查询。刷新后仍可查看进度。</p>
        <a-button v-if="turn.can_retry" type="outline" size="small" class="rounded-lg" :disabled="busy" @click="retry(turn)">重试本轮</a-button>

        <details v-if="turn.steps.length" class="tool-list">
          <summary>
            <icon-list aria-hidden="true" /> 实际执行的 {{turn.steps.length}} 次工具查询
            <icon-down class="disclosure-chevron" aria-hidden="true" />
          </summary>
          <div v-for="(step,index) in turn.steps" :key="index" class="observation">
            <b>{{step.title}}</b>
            <p v-if="step.tool==='check_statement_coverage'">{{coverageLine(step)}}</p>
            <p v-if="step.bank_reference">银行凭证 {{step.bank_reference}}</p>
            <p v-if="step.tool==='lookup_payout_group'">
              找到 {{step.facts.groups.length}} 组出款候选<span v-if="step.facts.link_basis==='shared_settlement_batch'"> · 账单批次号与渠道出款一致</span>
            </p>
            <p v-if="step.tool==='find_split_deposits' && step.facts.from && !step.facts.reason">
              候选查找区间 {{queryClock.format(new Date(step.facts.from))}} 至 {{queryClock.format(new Date(step.facts.to))}}
            </p>
            <template v-if="step.tool==='find_split_deposits' && step.facts.excluded.length">
              <p>已排除的银行流水</p>
              <ul>
                <li v-for="item in step.facts.excluded" :key="item.record">{{item.record}} · {{exclusionBasis(item)}}</li>
              </ul>
            </template>
            <ul v-if="step.facts.links?.length">
              <li v-for="link in step.facts.links" :key="link.bank_reference+link.payout">{{link.bank_reference}} 已关联 {{link.payout}}</li>
            </ul>
            <div v-for="record in step.evidence" :key="record.id" class="record">
              <a-button type="text" size="small" class="rounded-lg evidence-button" :disabled="busy" @click="showEvidence(record)">
                {{sourceNames[record.source_system]}} · {{record.record}} · {{record.amount_text}}
              </a-button>
              <div v-if="selected?.id===record.id" class="source-row">
                <p>{{selected.row.name}} · 第 {{selected.row.row}} 行</p>
                <dl><div v-for="(field,key) in selected.row.values" :key="key"><dt>{{key}}</dt><dd>{{field}}</dd></div></dl>
              </div>
            </div>
          </div>
        </details>

        <section v-for="(candidate,index) in turn.result?.candidates || []" :key="index" class="candidate">
          <b v-if="candidate.kind==='split_deposit'">分笔到账候选 · {{candidate.bank_references.join('、')}}</b>
          <b v-else>匹配候选 · {{candidate.bank_reference}}</b>
          <p>出款 {{candidate.payout_ids.join('、')}}</p>
          <p>出款合计 {{candidate.display.expected}} · {{candidate.kind==='split_deposit'?'银行候选合计':'银行入账'}} {{candidate.display.actual}} · 差额 {{candidate.display.difference}}</p>
          <p v-if="turn.reviews[String(index)]" class="review-note">
            {{turn.reviews[String(index)]!.decision==='ACCEPT'?'财务已确认':'财务已排除'}} · {{turn.reviews[String(index)]!.note}}
          </p>
          <template v-else-if="mayReview(turn)">
            <p v-if="!candidate.eligible_for_review">凭证不足以确认归属，可打开查询记录核对原始行，补证或人工排除。</p>
            <label>候选复核依据
              <textarea v-model="reviewNotes[reviewKey(turn,index)]" rows="2" maxlength="1500"></textarea>
            </label>
            <div class="actions">
              <a-button v-if="candidate.eligible_for_review" type="primary" size="small" class="rounded-lg"
                :disabled="busy || !reviewNotes[reviewKey(turn,index)]?.trim()" @click="candidateReview(turn,index,'ACCEPT')">确认匹配</a-button>
              <a-button type="secondary" size="small" class="rounded-lg" :disabled="busy || !reviewNotes[reviewKey(turn,index)]?.trim()"
                @click="candidateReview(turn,index,'REJECT')">排除候选</a-button>
            </div>
          </template>
        </section>
      </div>
    </article>

    <form class="composer" @submit.prevent="ask">
      <div class="actions">
        <a-button v-for="example in suggestions" :key="example" type="secondary" size="small" class="rounded-lg suggestion"
          :disabled="busy || pending" @click="draft=example">{{example}}</a-button>
      </div>
      <label>工单追问<textarea v-model="draft" rows="2" maxlength="600" placeholder="例如，哪份银行账单还需要补传？"></textarea></label>
      <div class="composer-actions">
        <a-button html-type="submit" type="primary" class="rounded-lg" :disabled="busy || pending || !draft.trim() || !conversation">
          <template #icon><icon-send aria-hidden="true" /></template>
          发送追问
        </a-button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.followup {
  min-width: 0;
  margin-top: 22px;
  padding-top: 16px;
  border-top: 1px solid var(--color-border-2);
}

.followup-header, .message-header, .agent-name, .actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.followup-header, .message-header { justify-content: space-between; }
.followup h3 { margin: 0; font-size: 15px; font-weight: 600; }
.followup p { margin: 4px 0; }
.followup-header p, .followup small, .historical { color: var(--color-text-2); }
.turn { display: grid; gap: 10px; margin: 14px 0; }
.user-message, .agent-message { min-width: 0; padding: 12px; border-radius: 12px; overflow-wrap: anywhere; }
.user-message { justify-self: end; max-width: 86%; background: rgb(var(--primary-1)); }
.agent-message { border: 1px solid var(--color-border-2); background: var(--color-bg-2); }
.agent-message .answer { margin-top: 10px; white-space: pre-line; }
.tool-list { margin: 12px 0 4px; }
.tool-list summary {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 8px;
  background: var(--color-fill-2);
  color: var(--color-text-2);
  font-size: 13px;
  cursor: pointer;
  list-style: none;
}

.tool-list summary::-webkit-details-marker { display: none; }
.tool-list summary:focus-visible { outline: 2px solid rgb(var(--primary-6)); outline-offset: 2px; }
.tool-list[open] .disclosure-chevron { transform: rotate(180deg); }
.observation { padding: 10px 0; border-bottom: 1px solid var(--color-border-1); }
.observation ul { margin-block: 6px; padding-inline-start: 18px; list-style: disc; }
.record { margin-top: 4px; }
.evidence-button, .suggestion { max-width: 100%; height: auto; min-height: 24px; white-space: normal; overflow-wrap: anywhere; text-align: left; }
.source-row { margin: 6px 0; padding: 8px 10px; border-radius: 8px; background: var(--color-fill-1); }
.source-row dl { display: grid; gap: 6px; }
.source-row dl>div { display: grid; grid-template-columns: minmax(72px, 1fr) minmax(0, 2fr); gap: 8px; }
.source-row dt, .review-note { color: var(--color-text-2); }
.source-row dd { white-space: pre-wrap; }

.candidate {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-border-1);
  border-radius: 8px;
  background: var(--color-fill-1);
}

.composer {
  margin-top: 16px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.composer:focus-within { border-color: rgb(var(--primary-4)); }
.composer-actions { display: flex; justify-content: flex-end; }
.followup label { display: grid; gap: 6px; margin: 8px 0; }
.followup textarea {
  width: 100%;
  min-height: 60px;
  padding: 6px 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
  resize: vertical;
}

.followup textarea:focus { border-color: rgb(var(--primary-6)); outline: 1px solid rgb(var(--primary-6)); }
</style>
