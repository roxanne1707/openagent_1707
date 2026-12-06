<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { get, post } from '@/utils/request'
import PayReconConversation from './PayReconConversation.vue'
type Row = Record<string, any>
type Reply = {data:any}
const board=ref<{files:Row[],runs:Row[],cases:Row[],distribution?:Row[]}>({files:[],runs:[],cases:[]})
const active=ref<Row>(), busy=ref(false), notice=ref(''), issue=ref(''), filter=ref('')
const originalRow=ref<Row>(), correction=ref(''), cited=ref('')
const source = ref('merchant')
const file = ref<File>()
const preview = ref<{columns:string[], samples:string[][], fields:string[]}>()
const mapping = ref<Record<string,string>>({})
const supplementFor = ref('')
const sampleStatement = ref('')
const workday = ref<Row | null>(null)
const note = ref('')
const localDate = new Date().toLocaleDateString('sv-SE')
const localInput = (value:Date) => new Date(value.getTime()-value.getTimezoneOffset()*60000).toISOString().slice(0,16)
const observation = ref(localInput(new Date()))
const scope = ref({channel:'JadePay',currency:'USD',from:localDate,to:localDate})
const declared = ref({...scope.value})
const sourceNames:Record<string,string> = {merchant:'商户流水',channel:'渠道结算账单',bank:'银行入账账单'}
const fieldNames:Record<string,string> = {
  kind:'记录类型',id:'流水编号',channel:'渠道',currency:'币种',amount:'金额',time:'业务时间（含时区）',
  order:'订单号',transaction:'支付交易号',batch:'结算批次号',payout:'出款引用',state:'交易状态',
  settle_currency:'结算币种',fx_rate:'汇率',settled_gross:'换汇后原金额'
}
const queues = [
  {label:'待补资料',states:['WAITING_FOR_DATA']},
  {label:'待调查',states:['NEW','INVESTIGATING']},
  {label:'待复核',states:['PENDING_REVIEW']},
  {label:'已处理',states:['DONE']},
]
const gapsText = (item:Row) => sourceNames[item.source]+' '+item.from+(item.from===item.to?'':' 至 '+item.to)
const dateText = (value:string) => new Intl.DateTimeFormat('zh-CN',{dateStyle:'short',timeStyle:'short'}).format(new Date(value))
const hasBlockingGap = computed(() => {
  const item = active.value
  if (!item) return false
  if (item.recheck) return item.recheck.outcome !== 'INVESTIGATE'
  return Boolean(item.detail.missing?.length || item.detail.needs_timing)
})
const selectedFiles=ref<string[]>([])
const page=ref(0)
const current=ref(''), tab=ref('今日待办')
const titles:Record<string,string> = {
  FEE_MISMATCH:'手续费扣得对吗？', BANK_MISSING:'渠道已出款，银行到账了吗？',
  REFUND_MISMATCH:'这笔退款在两边都记账了吗？', DUPLICATE_TRANSACTION:'同一笔支付被结算了两次吗？',
  AMOUNT_MISMATCH:'两边记录的金额为什么不同？', PARTIAL_CAPTURE:'这笔支付只收到了部分款项吗？',
  SETTLEMENT_DELAY:'这批资金到期出款了吗？', PAYOUT_MISMATCH:'出款与到账金额一致吗？',
  FX_MISMATCH:'换汇后的金额算对了吗？', MISSING_TRANSACTION:'另一边有这笔交易吗？',
  UNMATCHED_REFERENCE:'这笔流水对应哪笔交易？', AMBIGUOUS_MATCH:'多条候选流水，哪条属于这笔交易？'
}
const tasks:Record<string,string> = {ledger:'核对订单和商户流水', settlement:'核对渠道结算分录和手续费', bank:'查找出款与银行入账', refunds:'核对退款记录', calculate_difference:'复算资金差额', payout_trace:'追查出款来源'}
const outcomes:Record<string,string> = {completed:'已完成', failed:'未完成', replanned:'已调整计划'}
function money(value:number|null,currency:string,absolute=false){
  if(value==null)return '待补证'
  const format=new Intl.NumberFormat('zh-CN',{style:'currency',currency,currencyDisplay:'code'})
  const digits=format.resolvedOptions().maximumFractionDigits ?? 2
  return format.format((absolute?Math.abs(value):value)/10**digits)
}
function description(d:Row){
  if(d.type==='FEE_MISMATCH' && d.expected!=null && d.actual!=null){
    const extra=Math.abs(d.actual)-Math.abs(d.expected)
    return '按渠道规则应扣 '+money(d.expected,d.currency,true)+'，账单实扣 '+money(d.actual,d.currency,true)+'，'+(extra>=0?'多扣 ':'少扣 ')+money(extra,d.currency,true)+'。'
  }
  return d.basis
}
const needsReopen = computed(() => active.value?.recheck?.outcome!=null &&
  active.value.recheck.outcome!=='MATCHED' && (!active.value.recheck.case_version || active.value.recheck.case_version===active.value.version)
  && ['RESOLVED','FALSE_POSITIVE','CONFIRMED'].includes(active.value.state))
const canCloseConfirmed = computed(() => active.value?.state==='CONFIRMED' &&
  (active.value.followup_confirmed || !active.value.recheck || (active.value.recheck.outcome==='INVESTIGATE' &&
    active.value.report?.run===active.value.recheck.run)))
const featured=computed(()=>{
  const fees=board.value.cases.filter(c=>c.run===current.value && c.type==='FEE_MISMATCH')
  return fees.find(c=>c.state==='RESOLVED') ?? fees.find(c=>c.state==='PENDING_REVIEW') ?? fees[0]
})
async function viewFeatured(){
  if(!featured.value)return
  tab.value='工单'
  filter.value=''
  await open(featured.value.id)
  document.getElementById('investigation-detail')?.scrollIntoView({block:'start'})
}
const cases=computed(()=>board.value.cases.filter(c=>(!current.value || c.run===current.value) && [c.type,titles[c.type],c.channel,c.state,c.reference,c.severity,c.date,String(c.difference)].join(' ').toLowerCase().includes(filter.value.toLowerCase())))
const run=computed(()=>board.value.runs.find(x=>x.id===current.value))
const prefix='/payrecon'
const status:Record<string,string>={NEW:'待调查',INVESTIGATING:'调查中',PENDING_REVIEW:'待复核',WAITING_FOR_DATA:'待补证',CONFIRMED:'已确认',RESOLVED:'已处理',FALSE_POSITIVE:'误报'}
async function refresh() {
  const query = current.value ? '?run='+encodeURIComponent(current.value)+'&page='+page.value : ''
  const [boardReply,queueReply] = await Promise.all([
    get<Reply>(prefix+'/board'+query),
    get<Reply>(prefix+'/workday'+query),
  ])
  board.value=boardReply.data
  workday.value=queueReply.data
  if (!current.value) current.value=workday.value?.run || board.value.runs[0]?.id || ''
}
async function open(id:string) {
  if(active.value?.id!==id){originalRow.value=undefined;correction.value='';cited.value='';note.value=''}
  active.value=(await get<Reply>(prefix+'/cases/'+id)).data
}
async function showEvidence(id:string) {
  if(active.value) originalRow.value=(await get<Reply>(prefix+'/cases/'+active.value.id+'/evidence/'+encodeURIComponent(id))).data
}
async function action(fn:()=>Promise<void>) {
  busy.value=true;issue.value='';notice.value=''
  try{await fn()}catch(e){issue.value=e instanceof Error?e.message:String(e)}finally{busy.value=false}
}
function filePayload() {
  if(!file.value) throw Error('请选择 CSV 文件')
  const body = new FormData()
  body.append('file',file.value)
  body.append('source',source.value)
  return body
}
function resetFile(event?:Event) {
  file.value=(event?.target as HTMLInputElement | undefined)?.files?.[0]
  preview.value=undefined
  mapping.value={}
}
async function inspect() {
  await action(async()=>{
    preview.value=(await post<Reply>(prefix+'/imports/preview',{body:filePayload()})).data
    mapping.value=Object.fromEntries(preview.value!.fields.filter(key=>preview.value!.columns.includes(key)).map(key=>[key,key]))
  })
}
function showCase(id:string) {
  return action(async()=>{await open(id);filter.value='';tab.value='工单'})
}
async function demo(workflow:"1"|"2"|"3"="1") {
  await action(async()=>{
    const config=(await post<Reply>(prefix+'/demo?workflow='+workflow,{})).data
    observation.value=localInput(new Date(config.as_of))
    selectedFiles.value=config.files
    scope.value=config.workday
    declared.value={...config.workday}
    sampleStatement.value=config.supplement
    const result=await submitRun()
    current.value=result.run
    page.value=0
    active.value=undefined
    supplementFor.value=''
    await refresh()
    tab.value='今日待办'
    if (workflow==='2') {
      notice.value='已载入合并到账示例。打开 PR-P2-PAYOUT-A 追问。'
    } else if (workflow==='3') {
      notice.value='已载入三个分笔到账示例。可从 PR-SPLIT-UNIQUE 开始核查。'
    } else {
      const needsStatement=workday.value?.cases.some((row:Row)=>row.reference==='PR-WD-LATE' && row.bucket==='WAITING_FOR_DATA')
      notice.value=needsStatement?'已导入并核对示例账单。打开待补资料中的工单，体验补传复查。'
        :'示例批次已有处理记录，可打开工单查看证据与操作历史。'
    }
  })
}
function revisitWorkday() {
  if (!workday.value) return
  scope.value={...workday.value.workday}
  declared.value={...scope.value}
  observation.value=localInput(new Date(workday.value.as_of))
  selectedFiles.value=[...workday.value.input_files]
  supplementFor.value=''
  tab.value='账单与批次'
}
function submitRun() {
  return post<Reply>(prefix+'/runs',{body:{files:selectedFiles.value,workday:scope.value,
    as_of:new Date(observation.value).toISOString()}}).then(r=>r.data)
}
function beginSupplement() {
  const item=active.value
  if(!item)return
  supplementFor.value=item.id
  const gap=(item.recheck?.missing || item.detail.missing || [])[0]
  source.value=gap?.source || 'bank'
  declared.value=gap ? {channel:gap.channel,currency:gap.currency,from:gap.from,to:gap.to} :
    {channel:item.detail.channel,currency:item.detail.currency,from:item.detail.date,to:item.detail.date}
  resetFile()
  tab.value='账单与批次'
}
function getSample() {
  const url=URL.createObjectURL(new Blob([sampleStatement.value],{type:'text/csv'}))
  const link=document.createElement('a')
  link.href=url
  link.download='workday-bank-0608.csv'
  link.click()
  setTimeout(()=>URL.revokeObjectURL(url),1000)
}
async function upload() {
  await action(async()=>{
    const body=filePayload()
    if(!preview.value || preview.value.fields.slice(0,6).some(key=>!mapping.value[key])) throw Error('请先预览并匹配所有必填列')
    body.append('mapping',JSON.stringify(Object.fromEntries(Object.entries(mapping.value).filter(([,v])=>v))))
    body.append('coverage',JSON.stringify(declared.value))
    const result=(await post<Reply>(prefix+'/imports',{body})).data
    if(supplementFor.value){
      const id=supplementFor.value
      const checked=(await post<Reply>(prefix+'/cases/'+id+'/recheck',{body:{files:[result.file_id]}})).data
      await open(id)
      tab.value='工单'
      supplementFor.value=''
      await refresh()
      notice.value=checked.recheck.label
    }else{
      selectedFiles.value=[...new Set([...selectedFiles.value,result.file_id])]
      await refresh()
      notice.value=result.replayed?'此文件已登记，可以重新选入批次。':'账单及覆盖区间已登记。'
    }
    resetFile()
  })
}
async function reconcile() {
  await action(async()=>{
    const result=await submitRun()
    current.value=result.run
    page.value=0
    active.value=undefined
    await refresh()
    tab.value='今日待办'
  })
}
async function reviewRecheck(state:'RESOLVED'|'NEW') {
  if(!active.value?.recheck || !note.value.trim())return
  const item=active.value
  await action(async()=>{
    active.value=(await post<Reply>(prefix+'/cases/'+item.id+'/review',{
      body:{version:item.version,state,recheck_run:item.recheck.run,note:note.value}
    })).data
    note.value=''
    await refresh()
    notice.value=state==='RESOLVED'?'已确认新批次匹配并关单。':'已重新打开工单。'
  })
}
async function investigate(){if(!active.value)return;const id=active.value.id;await action(async()=>{await post(prefix+'/cases/'+id+'/investigate',{});await open(id);await refresh()})}
async function review(state:string){if(!active.value)return;const c=active.value;await action(async()=>{active.value=(await post<Reply>(prefix+'/cases/'+c.id+'/review',{body:{version:c.version,state,note:note.value,decision:state==='CONFIRMED' && correction.value ? {root_cause:correction.value,evidence_ids:cited.value.split(',').map(v=>v.trim()).filter(Boolean)}:undefined}})).data;note.value='';await refresh()})}
let timer:ReturnType<typeof setInterval>,polling=false
onMounted(()=>{
  void action(refresh)
  timer=setInterval(async()=>{
    if (active.value?.state!=='INVESTIGATING' || polling || busy.value) return
    const id=active.value.id
    polling=true
    try {
      const reply=await get<Reply>(prefix+'/cases/'+id)
      if (active.value?.id===id && !busy.value) active.value=reply.data
      if(!busy.value) await refresh()
    } catch(e) {
      issue.value=e instanceof Error?e.message:String(e)
    } finally {
      polling=false
    }
  },2500)
})
onUnmounted(()=>clearInterval(timer))
</script>
<template>
<main class="recon bg-gray-50 text-gray-900">
<div class="recon-content">
<RouterLink to="/home" class="mobile-home"><icon-left aria-hidden="true" /> OpenAgent</RouterLink>
<header class="page-header">
  <div>
    <div class="page-title">
      <a-avatar :size="32" class="shrink-0 bg-blue-700" aria-hidden="true"><icon-dashboard :size="18" /></a-avatar>
      <h1>支付差错调查</h1>
    </div>
    <p class="muted">核对商户、支付渠道和银行的记录，查清每一笔差额。</p>
  </div>
  <div class="demo-actions">
    <a-button type="primary" class="rounded-lg" :disabled="busy" @click="demo()">导入合成示例</a-button>
    <a-button type="secondary" class="rounded-lg" :disabled="busy" @click="demo('2')">试用合并到账调查</a-button>
    <a-button type="secondary" class="rounded-lg" :disabled="busy" @click="demo('3')">试用分笔到账调查</a-button>
  </div>
</header>
<div v-if="issue || notice" class="notice">
  <a-alert v-if="issue" type="error" show-icon role="alert">{{issue}}</a-alert>
  <a-alert v-else type="success" show-icon role="status">{{notice}}</a-alert>
</div>
<nav class="section-nav" aria-label="对账导航">
  <button v-for="name in ['今日待办','工单','账单与批次']" :key="name" type="button" :disabled="busy"
    :class="{selected:name===tab}" :aria-pressed="name===tab" @click="tab=name">{{name}}</button>
</nav>
<section v-if="tab==='今日待办'" class="overview">
  <div class="section-head">
    <div>
      <h2>今日待办</h2>
      <p v-if="workday" class="muted">{{workday.workday.channel}} · {{workday.workday.currency}} · {{workday.workday.from}} 至 {{workday.workday.to}}</p>
    </div>
    <div v-if="workday" class="batch-actions">
      <span class="muted">观察截止 {{dateText(workday.as_of)}}</span>
      <a-button type="secondary" size="small" class="rounded-lg" :disabled="busy" @click="revisitWorkday">查看批次账单</a-button>
    </div>
  </div>
  <article v-if="!workday" class="surface empty-workday">
    <a-empty description="选定账期并导入账单，查看这批资金哪些需要补资料、哪些已到期需要调查。" />
    <a-button type="primary" class="rounded-lg" @click="tab='账单与批次'">导入账单</a-button>
  </article>
  <template v-else>
    <h3 class="group-title">原批次账单覆盖</h3>
    <section class="source-grid" aria-label="原批次账单覆盖">
      <article v-for="item in workday.source_status" :key="item.source" class="surface coverage-card">
        <div class="surface-heading">
          <h3>{{sourceNames[item.source]}}</h3>
          <a-tag :color="item.missing.length?'orange':'green'" size="small">{{item.missing.length?'有待补区间':'本账期已覆盖'}}</a-tag>
        </div>
        <p v-for="gap in item.missing" :key="gap.from" class="coverage-gap">{{gapsText(gap)}}</p>
        <details v-if="item.covered.length" class="quiet-details"><summary>查看已登记区间</summary>
          <p v-for="span in item.covered" :key="span.from">{{span.from}} 至 {{span.to}}</p>
        </details>
      </article>
    </section>
    <section class="queue-grid">
      <article class="surface queue-card">
        <h3 class="queue-title"><icon-clock-circle aria-hidden="true" /> 等待结算</h3>
        <p v-if="!workday.waiting_details.length" class="muted">当前无等待记录</p>
        <div v-for="row in workday.waiting_details" :key="row.kind+row.reference">
          <b>{{row.reference}}</b><br />预计 {{dateText(row.due_at)}} 后复查
          <p v-for="gap in row.missing || []" :key="gap.source+gap.from"><small>同时待补{{gapsText(gap)}}</small></p>
        </div>
      </article>
      <article v-for="queue in queues" :key="queue.label" class="surface queue-card">
        <h3 class="queue-title">{{queue.label}}</h3>
        <p v-if="!workday.cases.some((row:Row)=>queue.states.includes(row.bucket))" class="muted">当前无工单</p>
        <button v-for="row in workday.cases.filter((row:Row)=>queue.states.includes(row.bucket))" :key="row.id"
          type="button" class="case" :disabled="busy" @click="showCase(row.id)">
          <b>{{titles[row.type] || row.type}}</b>
          <span class="muted">{{row.reference}} · {{money(row.expected,row.currency,true)}}</span>
          <small v-if="row.recheck_label">{{row.bucket==='DONE' ? '已人工处理' : row.recheck_label}}</small>
          <small v-for="gap in row.missing" :key="gap.source+gap.from">请补传{{gapsText(gap)}}</small>
          <small v-if="row.needs_timing">到账时限待核实</small>
        </button>
      </article>
    </section>
  </template>
</section>
<section v-else-if="tab==='账单与批次'" class="panes intake">
  <article class="surface">
    <h2>{{supplementFor?'为当前工单补传资料':'导入账单'}}</h2>
    <p v-if="supplementFor">工单 {{active?.detail.reference}} · 文件通过校验后复查本工单。</p>
    <a-button v-if="supplementFor && sampleStatement && active?.detail.reference==='PR-WD-LATE'"
      type="outline" class="rounded-lg" @click="getSample">下载缺少的示例账单</a-button>
    <label>来源<select v-model="source" @change="resetFile()">
      <option v-for="(label,key) in sourceNames" :key="key" :value="key">{{label}}</option>
    </select></label>
    <label>CSV 文件<input :key="source" type="file" accept=".csv" @change="resetFile"/></label>
    <a-button type="secondary" class="rounded-lg" :disabled="busy || !file" @click="inspect">预览 CSV</a-button>
    <template v-if="preview">
      <div class="table-scroll" v-if="preview.samples.length"><table>
        <thead><tr><th v-for="column in preview.columns" :key="column">{{column}}</th></tr></thead>
        <tbody><tr v-for="(row,index) in preview.samples" :key="index"><td v-for="(value,col) in row" :key="col">{{value}}</td></tr></tbody>
      </table></div><p v-else>此文件没有流水行。可登记一份明确的零笔账单。</p>
      <div class="mapping">
        <label v-for="key in preview.fields.slice(0,6)" :key="key">{{fieldNames[key]}}
          <select v-model="mapping[key]"><option value="">选择 CSV 列</option><option v-for="col in preview.columns" :key="col">{{col}}</option></select>
        </label>
      </div>
      <details><summary>关联与结算字段</summary><div class="mapping">
        <label v-for="key in preview.fields.slice(6)" :key="key">{{fieldNames[key]}}
          <select v-model="mapping[key]"><option value="">使用同名列或留空</option><option v-for="col in preview.columns" :key="col">{{col}}</option></select>
        </label>
      </div></details>
      <h3>确认账单范围</h3>
      <div class="mapping">
        <label>账单渠道<input v-model="declared.channel" /></label>
        <label>账单币种<input v-model="declared.currency" maxlength="3" /></label>
        <label>账单开始日期<input type="date" v-model="declared.from" /></label>
        <label>账单结束日期<input type="date" v-model="declared.to" /></label>
      </div>
      <p>请按账单声明填写日期，即使某天没有交易。</p>
      <a-button type="primary" class="rounded-lg" :disabled="busy" @click="upload">{{supplementFor?'上传并复查原工单':'确认范围并导入'}}</a-button>
    </template>
    <a-button v-if="supplementFor" type="text" class="rounded-lg" @click="supplementFor='';resetFile();tab='工单'">返回工单</a-button>
  </article>
  <article v-if="!supplementFor" class="surface">
    <h2>执行对账</h2>
    <div class="mapping">
      <label>对账渠道<input v-model="scope.channel" /></label>
      <label>对账币种<input v-model="scope.currency" maxlength="3" /></label>
      <label>账期开始<input type="date" v-model="scope.from" /></label>
      <label>账期结束<input type="date" v-model="scope.to" /></label>
    </div>
    <label>观察截止（本机时间）<input type="datetime-local" v-model="observation" /></label>
    <h3>选择本批次账单</h3>
    <label v-for="f in board.files" :key="f.source+f.hash">
      <span><input v-model="selectedFiles" type="checkbox" :value="f.source+':'+f.hash" /> {{f.name}} · {{sourceNames[f.source]}}</span>
    </label>
    <a-button type="primary" class="rounded-lg" :disabled="busy || !selectedFiles.length" @click="reconcile">开始对账</a-button>
  </article>
</section>
<section v-else>
  <div class="filters">
    <select v-model="current" aria-label="对账批次" @change="page=0;active=undefined;action(refresh)">
      <option v-for="r in board.runs" :key="r.id" :value="r.id">{{r.created_at.slice(0,19)}} · {{r.id.slice(0,7)}}</option>
    </select>
    <a-input v-model="filter" class="rounded-lg" allow-clear aria-label="筛选工单" placeholder="筛选差错类型、渠道、日期、状态、严重度或金额" />
  </div>
  <div v-if="(run?.case_count || 0)>500" class="inline-actions">
    <a-button size="small" :disabled="!page" @click="page--;action(refresh)">上一页</a-button>
    <span>第 {{page+1}} 页</span>
    <a-button size="small" :disabled="(page+1)*500>=run?.case_count" @click="page++;action(refresh)">下一页</a-button>
  </div>
  <p v-if="!board.runs.length" class="muted">请到“账单与批次”导入文件并执行对账。</p>
  <div class="panes cases-layout">
    <article class="surface case-list">
      <h2>异常工单</h2>
      <div v-if="featured" class="featured">
        <h3>先看一笔手续费差错</h3>
        <p>{{description(featured)}}</p>
        <a-button type="text" class="rounded-lg" :disabled="busy" @click="action(viewFeatured)">查看这笔差额的依据</a-button>
      </div>
      <button v-for="c in cases" :key="c.id" type="button" class="case"
        :class="{selected:c.id===active?.id}" :aria-pressed="c.id===active?.id" @click="action(()=>open(c.id))">
        <b>{{titles[c.type] || c.type}}</b>
        <small>{{c.type}}</small>
        <span class="muted">{{status[c.state]}} · {{c.channel}}</span>
        <small>{{c.reference}}</small>
      </button>
      <a-empty v-if="board.runs.length && !cases.length" description="当前没有符合条件的工单" />
    </article>
    <article v-if="active" id="investigation-detail" class="surface case-detail">
      <h2>{{titles[active.detail.type] || active.detail.type}}</h2>
      <p>{{description(active.detail)}}</p>
      <p class="muted">{{status[active.state]}} · {{active.detail.reference}}</p>
      <dl class="case-amounts" aria-label="应计、实记与差额">
        <div><dt>应计</dt><dd>{{money(active.detail.expected,active.detail.currency)}}</dd></div>
        <div><dt>实记</dt><dd>{{money(active.detail.actual,active.detail.currency)}}</dd></div>
        <div><dt>差额</dt><dd>{{money(active.detail.difference,active.detail.currency)}}</dd></div>
      </dl>
      <div v-if="active.recheck" class="recheck">
        <h3>{{active.state==='RESOLVED' && active.recheck.outcome==='MATCHED' ? '已确认新批次匹配' : active.recheck.label}}</h3>
        <p class="muted">新批次 {{active.recheck.run.slice(0,8)}} · 原批次 {{active.run.slice(0,8)}}</p>
        <p v-for="finding in active.recheck.findings" :key="finding.type+finding.basis">
          {{titles[finding.type] || finding.type}} · 应计 {{money(finding.expected,finding.currency)}} · 实记 {{money(finding.actual,finding.currency)}}
        </p>
        <p v-if="active.recheck.matched_amount!=null">新批次匹配 {{money(active.recheck.matched_amount,active.detail.currency)}}</p>
        <div v-if="active.recheck.evidence?.length" class="inline-actions">
          <a-button v-for="item in active.recheck.evidence" :key="item.id" type="outline" size="small" class="rounded-lg evidence-button"
            @click="action(()=>showEvidence(item.id))">{{item.record}} · 第 {{item.row}} 行</a-button>
        </div>
        <p v-if="originalRow">{{originalRow.name}} · 第 {{originalRow.row}} 行</p>
        <pre v-if="originalRow">{{JSON.stringify(originalRow.values,null,2)}}</pre>
      </div>
      <p v-for="gap in (active.recheck?.missing || active.detail.missing || [])" :key="gap.source+gap.from" class="coverage-gap">请补传{{gapsText(gap)}}</p>
      <div class="inline-actions">
        <a-button v-if="!hasBlockingGap && ['NEW','INVESTIGATING','WAITING_FOR_DATA','PENDING_REVIEW'].includes(active.state)"
          type="primary" class="rounded-lg" :disabled="busy" @click="investigate">{{active.state==='INVESTIGATING'?'检查任务':'调查此工单'}}</a-button>
        <a-button v-if="workday?.run===active.run && active.state!=='INVESTIGATING' && active.recheck?.outcome!=='MATCHED'"
          type="outline" class="rounded-lg" :disabled="busy" @click="beginSupplement">补传账单</a-button>
      </div>
      <template v-if="active.report">
        <h3 class="detail-heading">调查结论</h3>
        <p>{{active.report.conclusion}}</p>
        <h3 class="detail-heading">OpenAgent 执行过的调查步骤</h3>
        <p v-for="s in active.report.plan.history" :key="s.id+s.status">{{tasks[s.query] || s.query}} · {{outcomes[s.status] || s.status}}</p>
        <p v-for="s in active.report.followups" :key="s.tool">{{s.reason==='payout_without_deposit'?'查到出款，尚未找到入账；追加核对批次和结算明细。':s.reason+' → '+s.tool}}</p>
        <details v-if="active.report.lifecycle" class="detail-disclosure">
          <summary>支付生命周期</summary>
          <p v-for="e in active.report.lifecycle" :key="e.entity">{{e.time}} · {{e.event}} · {{e.entity}}</p>
        </details>
        <h3 class="detail-heading">资金关联</h3>
        <div v-for="e in active.report.edges" :key="e.join('|')" class="edge">
          <code>{{e[0]}}</code> → <code>{{e[1]}}</code><small>{{e[2]}}</small>
        </div>
        <details class="detail-disclosure">
          <summary>原始凭证与计算过程</summary>
          <p>点击凭证编号查看原文件中的记录。</p>
          <div class="inline-actions">
            <template v-for="(e,k) in active.report.evidence" :key="k">
              <a-button v-if="e.evidence_type==='original_record'" type="outline" size="small" class="rounded-lg evidence-button"
                @click="action(()=>showEvidence(String(k)))">{{k}} · {{e.document_id}} · 第 {{e.row}} 行</a-button>
            </template>
          </div>
          <pre v-if="originalRow">{{JSON.stringify(originalRow,null,2)}}</pre>
        </details>
        <details class="detail-disclosure"><summary>完整调查报告</summary><pre>{{JSON.stringify(active.report,null,2)}}</pre></details>
      </template>
      <details v-if="active.report_history?.length" class="detail-disclosure">
        <summary>历史报告和证据</summary>
        <div v-for="previous in active.report_history" :key="previous.version">
          <p>批次 {{previous.run?.slice(0,8)}} · {{previous.conclusion}}</p>
          <div class="inline-actions">
            <a-button v-for="item in previous.evidence" :key="item.id" type="outline" size="small" class="rounded-lg evidence-button"
              @click="action(()=>showEvidence(item.id))">{{item.document}} · 第 {{item.row}} 行</a-button>
          </div>
        </div>
        <pre v-if="originalRow">{{JSON.stringify(originalRow,null,2)}}</pre>
      </details>
      <p v-if="active.human_review">人工裁决 · {{active.human_review.root_cause}} · {{active.human_review.evidence_ids.join(', ')}}</p>
      <template v-if="active.report">
        <label>更正根因（可选）<input v-model="correction" placeholder="填写报告中的根因代码" /></label>
        <label v-if="correction">复核证据编号<input v-model="cited" placeholder="例如 E1,E3" /></label>
      </template>
      <label v-if="needsReopen || !['RESOLVED','FALSE_POSITIVE'].includes(active.state)">人工复核记录<textarea v-model="note" /></label>
      <div class="inline-actions">
        <a-button v-if="active.recheck?.outcome==='MATCHED' && !['RESOLVED','FALSE_POSITIVE'].includes(active.state)"
          type="primary" class="rounded-lg" :disabled="busy||!note.trim()" @click="reviewRecheck('RESOLVED')">确认已匹配并关单</a-button>
        <a-button v-if="needsReopen" type="outline" class="rounded-lg" :disabled="busy||!note.trim()"
          @click="reviewRecheck('NEW')">重新打开复核</a-button>
        <a-button v-if="!hasBlockingGap && (active.state==='PENDING_REVIEW'||(active.state==='WAITING_FOR_DATA'&&correction&&cited))"
          type="primary" class="rounded-lg" :disabled="busy||!note.trim()" @click="review('CONFIRMED')">确认根因</a-button>
        <a-button v-if="active.recheck?.outcome!=='MATCHED' && ['WAITING_FOR_DATA','PENDING_REVIEW'].includes(active.state)"
          type="secondary" class="rounded-lg" :disabled="busy||!note.trim()" @click="review('FALSE_POSITIVE')">标记误报</a-button>
        <a-button v-if="canCloseConfirmed" type="primary" class="rounded-lg" :disabled="busy||!note.trim()"
          @click="review('RESOLVED')">关闭工单</a-button>
      </div>
      <PayReconConversation :key="active.id" :case-id="active.id" :version="active.version" :case-state="active.state"
        :has-payout="active.detail.records?.[0]?.kind === 'payout' && active.detail.records[0].amount > 0"
        @reviewed="action(async()=>{if(active)await open(active.id);await refresh()})" />
      <h3 class="detail-heading">操作记录</h3>
      <ul class="audit-list">
        <li v-for="a in active.audit" :key="a.stamp">{{a.stamp.slice(11,19)}} · {{status[a.state]}} · {{a.note}}</li>
      </ul>
    </article>
  </div>
</section>
</div>
</main>
</template>
<style scoped>
.recon {
  width: 100%;
  height: 100%;
  min-width: 0;
  overflow: auto;
  padding: 24px;
}

.recon-content {
  max-width: 1440px;
  margin-inline: auto;
}

.page-header,
.section-head,
.surface-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.page-title,
.demo-actions,
.batch-actions,
.section-nav,
.inline-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.page-title h1 { font-size: 18px; line-height: 26px; font-weight: 600; }
.recon h2 { font-size: 16px; line-height: 24px; font-weight: 600; }
.recon h3 { font-size: 14px; line-height: 22px; font-weight: 600; }
.recon p { margin: 6px 0; }
.recon small, .muted { color: var(--color-text-2); }
.mobile-home { display: none; }
.notice { margin-top: 16px; }
.section-nav { margin: 18px 0 22px; }

.section-nav button {
  min-height: 32px;
  padding: 4px 12px;
  border-radius: 8px;
  color: var(--color-text-2);
}

.section-nav button.selected { background: var(--color-fill-2); color: var(--color-text-1); font-weight: 600; }
.section-nav button:hover:not(:disabled) { background: var(--color-fill-3); }
.section-nav button:disabled, .case:disabled { opacity: .6; cursor: not-allowed; }
.section-nav button:focus-visible, .case:focus-visible, summary:focus-visible, .mobile-home:focus-visible {
  outline: 2px solid rgb(var(--primary-6));
  outline-offset: 2px;
}

.surface {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  overflow-wrap: anywhere;
}

.group-title { margin: 16px 0 8px; }
.source-grid, .queue-grid { display: grid; gap: 12px; margin-bottom: 16px; }
.source-grid { grid-template-columns: repeat(auto-fit, minmax(min(225px, 100%), 1fr)); }
.queue-grid { grid-template-columns: repeat(auto-fit, minmax(min(160px, 100%), 1fr)); align-items: start; }
.queue-card { min-height: 96px; }
.queue-title { display: flex; align-items: center; gap: 6px; margin-bottom: 8px; }
.queue-title svg, .coverage-gap { color: rgb(var(--orange-7)); }
.quiet-details { margin-top: 6px; color: var(--color-text-2); }
.recon summary { cursor: pointer; }
.empty-workday { display: grid; justify-items: center; gap: 12px; padding: 28px 16px; }

.panes {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  align-items: start;
  gap: 16px;
  margin-block: 16px;
}

.cases-layout { grid-template-columns: minmax(224px, .8fr) minmax(0, 1.7fr); }
.case-list:only-child { grid-column: 1 / -1; }
.filters { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 12px; }
.filters :deep(.arco-input-wrapper) { flex: 1 1 260px; }
.mapping { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(148px, 100%), 1fr)); gap: 0 12px; }
.recon label { display: grid; gap: 6px; margin: 12px 0; }
.recon label > select, .recon label > input, .recon label > textarea { width: 100%; }
.recon select, .recon input:not([type='checkbox']), .recon textarea {
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
}

.recon input:focus, .recon select:focus, .recon textarea:focus {
  border-color: rgb(var(--primary-6));
  outline: 1px solid rgb(var(--primary-6));
}

.recon textarea { min-height: 64px; resize: vertical; }
.recon input[type='checkbox'] { accent-color: rgb(var(--primary-6)); }
.table-scroll { overflow-x: auto; border: 1px solid var(--color-border-2); border-radius: 8px; margin: 12px 0; }
.table-scroll table { width: 100%; }
.table-scroll th, .table-scroll td { padding: 8px 12px; border-bottom: 1px solid var(--color-border-2); text-align: left; }
.table-scroll th { background: var(--color-fill-1); color: var(--color-text-2); font-weight: 500; }
.table-scroll tbody tr:last-child td { border-bottom: 0; }
.table-scroll td { max-width: 200px; overflow-wrap: anywhere; }
.intake h3 { margin-top: 12px; }

.case {
  display: grid;
  width: 100%;
  gap: 3px;
  margin-top: 8px;
  padding: 10px 12px;
  text-align: left;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
}

.case:hover:not(:disabled) { border-color: rgb(var(--primary-4)); background: var(--color-fill-1); }
.case.selected, .case.selected:hover { border-color: rgb(var(--primary-3)); background: rgb(var(--primary-1)); }
.case.selected b { color: rgb(var(--primary-7)); }
.featured, .recheck { margin-block: 12px; padding: 12px; border-radius: 8px; background: rgb(var(--primary-1)); }

.case-amounts {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin: 14px 0;
  padding: 12px;
  border-radius: 8px;
  background: var(--color-fill-1);
}

.case-amounts dt { font-size: 12px; color: var(--color-text-2); }
.case-amounts dd { margin-top: 4px; font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
.detail-heading { margin: 18px 0 8px; }
.detail-disclosure { margin-top: 10px; padding: 8px 0; border-bottom: 1px solid var(--color-border-1); }
.edge { padding: 6px 0; border-bottom: 1px solid var(--color-border-1); }
.edge small { display: block; }
.audit-list li { padding: 6px 0; color: var(--color-text-2); }
.evidence-button { max-width: 100%; height: auto; min-height: 24px; white-space: normal; overflow-wrap: anywhere; text-align: left; }
.recon pre { padding: 10px; background: var(--color-fill-1); border-radius: 8px; white-space: pre-wrap; overflow-wrap: anywhere; }

@media (max-width: 900px) {
  .panes, .cases-layout { grid-template-columns: minmax(0, 1fr); }
}

@media (max-width: 680px) {
  .recon { padding: 16px; }
  .mobile-home { display: inline-flex; align-items: center; gap: 4px; margin-bottom: 10px; color: var(--color-text-2); }
  .filters select { width: 100%; }
}
</style>
