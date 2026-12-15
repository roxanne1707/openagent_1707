<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { get, post } from '@/utils/request'
import PayReconConversation from './PayReconConversation.vue'
import PayReconEvidenceRow from './PayReconEvidenceRow.vue'
import {
  bankEvidenceLabels, bankEvidenceTones, formatEvidenceTime as dateText, payoutReferences,
  statementFields as fieldNames, type BankEvidenceRow, type OriginalStatementRow,
} from './payreconPresentation'
type Row = Record<string, any>
type Reply = {data:any}
type View = 'workday' | 'cases' | 'bills'
const board=ref<{files:Row[],runs:Row[],cases:Row[],distribution?:Row[]}>({files:[],runs:[],cases:[]})
const active=ref<Row>(), busy=ref(false), notice=ref(''), issue=ref(''), filter=ref('')
const originalRow=ref<OriginalStatementRow>(), correction=ref(''), cited=ref('')
const conversationEvidence = ref<{caseId:string; rows:BankEvidenceRow[]; ambiguous:boolean}>()
const source = ref('merchant')
const file = ref<File>()
const fileInput = ref<HTMLInputElement>()
const preview = ref<{columns:string[], samples:string[][], fields:string[]}>()
const mapping = ref<Record<string,string>>({})
const supplementFor = ref('')
const sampleStatement = ref<{ run:string; reference:string; name:string; csv:string }>()
const availableSample = computed(() => {
  const sample = sampleStatement.value
  return sample && active.value?.run===sample.run && active.value.detail.reference===sample.reference
    && source.value==='bank' && supplementFor.value===active.value.id ? sample : undefined
})
const workday = ref<Row | null>(null)
const note = ref('')
const localDate = new Date().toLocaleDateString('sv-SE')
const localInput = (value:Date) => new Date(value.getTime()-value.getTimezoneOffset()*60000).toISOString().slice(0,16)
const observation = ref(localInput(new Date()))
const scope = ref<{channel:string;currency:string;from:string;to:string;calendar_profile?:string}>({
  channel:'JadePay',currency:'USD',from:localDate,to:localDate,
})
const declared = ref({...scope.value})
const sourceNames:Record<string,string> = {merchant:'商户流水',channel:'支付渠道结算账单',bank:'银行入账账单'}
const views: {id:View; title:string}[] = [
  {id:'workday',title:'财务工作台'}, {id:'cases',title:'差错工单'}, {id:'bills',title:'账单管理'},
]
const queueGroups = [
  {id:'investigate',title:'待调查',metric:'待调查工单',buckets:['NEW','INVESTIGATING'],icon:'icon-list',tone:'info'},
  {id:'files',title:'待补资料',metric:'待补充资料',buckets:['WAITING_FOR_DATA'],icon:'icon-file',tone:'warning'},
  {id:'review',title:'待人工复核',metric:'待人工复核',buckets:['PENDING_REVIEW'],icon:'icon-user',tone:'warning'},
  {id:'done',title:'已处理',metric:'已处理工单',buckets:['DONE'],icon:'icon-check-circle',tone:'success'},
] as const
type QueueId = typeof queueGroups[number]['id'] | 'waiting'
const queueSelection = ref<QueueId>('investigate')
const queueCounts = computed(() => Object.fromEntries(queueGroups.map(group => [
  group.id, (workday.value?.cases || []).filter((row:Row) => group.buckets.some(bucket => bucket === row.bucket)).length,
])))
const queueOptions = computed(() => [
  ...queueGroups.slice(0,3).map(group=>({id:group.id,title:group.title,count:queueCounts.value[group.id]})),
  {id:'waiting' as const,title:'等待结算',count:workday.value?.waiting_details?.length || 0},
  {id:'done' as const,title:'已处理',count:queueCounts.value.done},
])
const queueRows = computed<Row[]>(() => {
  if (queueSelection.value==='waiting') return workday.value?.waiting_details || []
  const group = queueGroups.find(item=>item.id===queueSelection.value)
  return (workday.value?.cases || []).filter((row:Row) => group?.buckets.some(bucket=>bucket===row.bucket))
})
const gapsText = (item:Row) => sourceNames[item.source]+' '+item.from+(item.from===item.to?'':' 至 '+item.to)
const period = (span:Row) => span.from===span.to ? span.from : span.from+' 至 '+span.to
const hasBlockingGap = computed(() => {
  const item = active.value
  if (!item) return false
  if (item.recheck) return item.recheck.outcome !== 'INVESTIGATE'
  return Boolean(item.detail.missing?.length || item.detail.needs_timing)
})
const selectedFiles=ref<string[]>([])
const page=ref(0)
const current=ref(''), tab=ref<View>('workday')
const workspace=ref<HTMLElement>()
watch(tab,()=>workspace.value?.scrollTo({top:0}))
const titles:Record<string,string> = {
  FEE_MISMATCH:'渠道手续费差异', BANK_MISSING:'渠道已出款，银行未到账',
  REFUND_MISMATCH:'退款记录不一致', DUPLICATE_TRANSACTION:'疑似重复结算',
  AMOUNT_MISMATCH:'交易金额不一致', PARTIAL_CAPTURE:'支付部分入账',
  SETTLEMENT_DELAY:'渠道结算延迟', PAYOUT_MISMATCH:'出款与到账金额不一致',
  FX_MISMATCH:'换汇金额差异', MISSING_TRANSACTION:'缺少对应交易记录',
  UNMATCHED_REFERENCE:'流水引用未匹配', AMBIGUOUS_MATCH:'多笔流水待确认归属'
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
  if (d.type==='BANK_MISSING' && d.basis==='银行声明覆盖区间内无精确记录') {
    return '已覆盖的银行账期内，未找到与这笔出款对应的单笔入账。'
  }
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
  tab.value='cases'
  filter.value=''
  await open(featured.value.id)
  await nextTick()
  document.getElementById('investigation-detail')?.scrollIntoView({block:'start'})
}
const status:Record<string,string> = {
  NEW:'待调查', INVESTIGATING:'调查中', PENDING_REVIEW:'待人工复核', WAITING_FOR_DATA:'待补资料',
  CONFIRMED:'已确认', RESOLVED:'已处理', DONE:'已处理', FALSE_POSITIVE:'已标记误报',
}
const stateTones:Record<string,string> = {
  NEW:'warning', WAITING_FOR_DATA:'warning', PENDING_REVIEW:'warning', INVESTIGATING:'info',
  CONFIRMED:'success', RESOLVED:'success', DONE:'success',
}
const cases = computed(() => {
  const query=filter.value.trim().toLowerCase()
  return board.value.cases.filter(c=>(!current.value || c.run===current.value) &&
    [c.type,titles[c.type],c.channel,c.state,status[c.state],c.reference,c.id,c.severity,c.date,String(c.difference)]
      .join(' ').toLowerCase().includes(query))
})
const caseDates = computed(() => new Map(board.value.cases.map(item=>[item.id,item.date])))
const run = computed(()=>board.value.runs.find(x=>x.id===current.value))
const amountLabels = computed(() => active.value?.detail.type==='BANK_MISSING'
  ? ['渠道应出款','银行已入账','待核实差额'] : ['应计金额','实际金额','差额'])
function overviewAmount(key:string) {
  const detail = active.value?.detail
  if (!detail) return '—'
  if (detail.type==='BANK_MISSING' && detail[key]==null && !hasBlockingGap.value) return '待核实'
  return money(detail[key],detail.currency)
}
const openCaseGaps = computed<Row[]>(() => active.value?.recheck?.missing || active.value?.detail.missing || [])
const reportRecords = computed(() => Object.entries((active.value?.report?.evidence || {}) as Record<string,Row>)
  .filter(([, row])=>row.evidence_type==='original_record'))
const statementLinks = computed(() => [
  ...(active.value?.recheck?.evidence || []).map((row:Row)=>({id:row.id,reference:row.record,source:row.source_system,row:row.row})),
  ...reportRecords.value.map(([id,row])=>({id,reference:row.document_id,source:row.source_system,row:row.row})),
])
const recordKind:Record<string,string> = {
  order:'商户订单', payment:'支付交易', charge:'渠道交易', refund:'退款记录',
  fee:'手续费', settlement:'结算分录', batch:'结算批次', payout:'渠道出款', deposit:'银行入账',
}
const knownRecords = computed<Row[]>(() => active.value?.detail.records || [])
const currentFollowup = computed(() =>
  conversationEvidence.value?.caseId === active.value?.id ? conversationEvidence.value : undefined)
const bankEvidence = computed(() => {
  const rows = new Map<string,BankEvidenceRow>()
  for (const row of knownRecords.value.filter(row=>row.kind==='deposit')) {
    rows.set(row.id,{ reference:row.id,amountText:money(row.amount,row.currency),currency:row.currency,
      time:row.original_time || row.time,payouts:payoutReferences(row.payout),state:'observed' })
  }
  for (const [id, row] of reportRecords.value.filter(([,item])=>item.source_system==='bank')) {
    const reference=String(row.document_id).replace(/^deposit\//,'')
    const saved=rows.get(reference)
    if (saved) {
      saved.evidenceId=id
      continue
    }
    let amounts:Row = {}
    try { amounts=JSON.parse(row.text) || {} } catch { /* Older reports may omit structured amounts. */ }
    rows.set(reference, {
      evidenceId:id,reference,amountText:amounts.currency?money(amounts.amount,amounts.currency):'—',
      currency:amounts.currency,time:row.timestamp,payouts:[],state:'observed',
    })
  }
  for (const row of currentFollowup.value?.rows || []) rows.set(row.reference,row)
  const recheck = active.value?.recheck
  if (recheck?.outcome==='MATCHED' && recheck.evidence?.length) {
    const related = recheck.evidence.filter((row:Row)=>row.kind==='payout').map((row:Row)=>row.record)
    for (const row of recheck.evidence.filter((item:Row)=>item.kind==='deposit')) {
      rows.set(row.record,{evidenceId:row.id,reference:row.record,amountText:money(row.amount,row.currency),
        currency:row.currency,time:row.original_time || row.time,payouts:related,
        state:active.value?.state==='RESOLVED'?'confirmed':'matched'})
    }
  }
  return [...rows.values()]
})
const availableBankEvidence = computed(() => bankEvidence.value.filter(row=>row.state!=='excluded'))
const excludedBankEvidence = computed(() => bankEvidence.value.filter(row=>row.state==='excluded'))
const prefix='/payrecon'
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
  if(active.value?.id!==id){
    originalRow.value=undefined; conversationEvidence.value=undefined; correction.value='';cited.value='';note.value=''
  }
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
function selectSource(value:string) {
  if (value!==source.value) { source.value=value; resetFile() }
}
function chooseFile() {
  if (!fileInput.value) return
  fileInput.value.value=''
  fileInput.value.click()
}
async function inspect() {
  await action(async()=>{
    preview.value=(await post<Reply>(prefix+'/imports/preview',{body:filePayload()})).data
    mapping.value=Object.fromEntries(preview.value!.fields.filter(key=>preview.value!.columns.includes(key)).map(key=>[key,key]))
  })
}
function revealCase() {
  void nextTick(() => {
    if (window.matchMedia('(max-width: 940px)').matches) {
      document.getElementById('investigation-detail')?.scrollIntoView({block:'start'})
    }
  })
}
function showCase(id:string) {
  return action(async()=>{await open(id);filter.value='';tab.value='cases';revealCase()})
}
function selectCase(id:string) {
  return action(async()=>{await open(id);revealCase()})
}
async function demo(workflow:"1"|"2"|"3"|"4"="1") {
  await action(async()=>{
    const config=(await post<Reply>(prefix+'/demo?workflow='+workflow,{})).data
    observation.value=localInput(new Date(config.as_of))
    selectedFiles.value=config.files
    scope.value=config.workday
    declared.value={...config.workday}
    const result=await submitRun()
    sampleStatement.value=config.supplement && (workflow==='1' || workflow==='4') ? {
      run:result.run, csv:config.supplement,
      reference:workflow==='4'?'PR-CAL-PAYOUT':'PR-WD-LATE',
      name:workflow==='4'?'calendar-bank-1110.csv':'workday-bank-0608.csv',
    } : undefined
    current.value=result.run
    page.value=0
    active.value=undefined
    supplementFor.value=''
    await refresh()
    tab.value='workday'
    queueSelection.value=workflow==='4' && workday.value?.waiting_details.length ? 'waiting'
      : (workflow==='1' || workflow==='4') && workday.value?.cases.some((row:Row)=>row.bucket==='WAITING_FOR_DATA')
        ? 'files' : 'investigate'
    if (workflow==='2') {
      notice.value='已载入合并到账示例。打开 PR-P2-PAYOUT-A 追问。'
    } else if (workflow==='3') {
      notice.value='已载入三个分笔到账示例。可从 PR-SPLIT-UNIQUE 开始核查。'
    } else if (workflow==='4') {
      notice.value='已载入工作日结算示例。执行到期复查后，可在原工单补传银行账单并人工结案。'
    } else {
      const needsStatement=workday.value?.cases.some((row:Row)=>row.reference==='PR-WD-LATE' && row.bucket==='WAITING_FOR_DATA')
      notice.value=needsStatement?'已导入并核对示例账单。打开待补资料中的工单，体验补传复查。'
        :'示例批次已有处理记录，可打开工单查看证据与操作历史。'
    }
  })
}
function refreshDue() {
  return action(async()=>{
    const result=(await post<Reply>(prefix+'/operations/sweep',{})).data
    await refresh()
    if (workday.value?.cases.some((row:Row)=>row.bucket==='WAITING_FOR_DATA')) queueSelection.value='files'
    notice.value=result.rechecked ? '已复查 '+result.rechecked+' 条到期出款。请核对待补资料。' : '当前没有新增到期复查。'
  })
}
function revisitWorkday() {
  if (!workday.value) return
  scope.value={...workday.value.workday}
  declared.value={...scope.value}
  observation.value=localInput(new Date(workday.value.as_of))
  selectedFiles.value=[...workday.value.input_files]
  supplementFor.value=''
  tab.value='bills'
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
  tab.value='bills'
}
function useSample() {
  const sample=availableSample.value
  if (!sample) return
  resetFile()
  file.value=new File([sample.csv],sample.name,{type:'text/csv'})
  return inspect()
}
function getSample() {
  const sample=availableSample.value
  if (!sample) return
  const url=URL.createObjectURL(new Blob([sample.csv],{type:'text/csv'}))
  const link=document.createElement('a')
  link.href=url
  link.download=sample.name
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
      tab.value='cases'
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
    tab.value='workday'
    queueSelection.value='investigate'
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
  <main ref="workspace" class="recon pr-workspace">
    <div class="pr-nav-shell">
      <div class="pr-nav-inner">
        <RouterLink to="/home" class="pr-mobile-home" aria-label="返回 OpenAgent">
          <icon-left aria-hidden="true" /> OpenAgent
        </RouterLink>
        <nav class="pr-nav" aria-label="支付对账导航">
          <button v-for="view in views" :key="view.id" type="button" class="pr-tab"
            :class="{ 'is-selected': view.id===tab }" :aria-current="view.id===tab ? 'page' : undefined"
            :disabled="busy" @click="tab=view.id">{{ view.title }}</button>
        </nav>
        <RouterLink to="/payrecon/benchmark" class="pr-benchmark" aria-label="评测记录">
          <icon-file aria-hidden="true" /> <span>评测记录</span>
        </RouterLink>
      </div>
    </div>

    <div class="pr-content">
      <header class="pr-page-header">
        <div>
          <h1>{{ tab==='workday' ? '资金对账工作台' : tab==='cases' ? '差错工单' : '账单管理' }}</h1>
          <p v-if="tab==='workday'" class="pr-muted">统一管理支付渠道对账、银行到账情况及资金异常。</p>
        </div>
        <div v-if="tab==='workday'" class="pr-actions">
          <a-dropdown trigger="click" position="br">
            <a-button type="outline" :disabled="busy" class="pr-subtle-button">
              演示数据 <icon-down aria-hidden="true" />
            </a-button>
            <template #content>
              <a-doption @click="demo()">导入合成示例</a-doption>
              <a-doption @click="demo('2')">试用合并到账调查</a-doption>
              <a-doption @click="demo('3')">试用分笔到账调查</a-doption>
               <a-doption @click="demo('4')">试用工作日到账复查</a-doption>
            </template>
          </a-dropdown>
          <a-button type="primary" :disabled="busy" @click="tab='bills'">
            <template #icon><icon-upload aria-hidden="true" /></template>
            导入账单
          </a-button>
        </div>
      </header>

      <div v-if="issue || notice" class="pr-feedback">
        <a-alert v-if="issue" type="error" show-icon role="alert">{{ issue }}</a-alert>
        <a-alert v-else type="success" show-icon role="status">{{ notice }}</a-alert>
      </div>

      <section v-if="tab==='workday'" class="pr-page-stack" aria-label="资金对账工作台">
        <div v-if="!workday" class="pr-panel pr-empty">
          <a-spin v-if="busy" tip="正在读取账期" />
          <template v-else>
            <div class="pr-empty-icon"><icon-file aria-hidden="true" /></div>
            <h2>还没有对账数据，导入账单后即可开始资金核对。</h2>
            <a-button type="primary" @click="tab='bills'">导入账单</a-button>
          </template>
        </div>
        <template v-else>
          <div class="pr-current-period">
            <div>
              <strong>{{ workday.workday.channel }} · {{ workday.workday.currency }}</strong>
              <span class="pr-muted"> {{ period(workday.workday) }}</span>
              <span v-if="workday.workday.calendar_profile" class="pr-tag is-info">工作日演示规则</span>
            </div>
            <div class="pr-actions pr-period-actions">
              <span class="pr-muted">观察截止 {{ dateText(workday.as_of) }}</span>
              <a-button v-if="workday.workday.calendar_profile" type="outline" size="small" :disabled="busy" @click="refreshDue">
                执行到期复查
              </a-button>
              <a-button type="text" size="small" :disabled="busy" @click="revisitWorkday">查看批次账单</a-button>
            </div>
          </div>

          <div class="pr-kpis" aria-label="当前账期概览">
            <button v-for="group in queueGroups" :key="group.id" type="button" class="pr-panel pr-kpi"
              :aria-pressed="queueSelection===group.id" @click="queueSelection=group.id">
              <div>
                <span class="pr-kpi-label">{{ group.metric }}</span>
                <strong class="pr-kpi-value">{{ queueCounts[group.id] }}</strong>
              </div>
              <span :class="['pr-kpi-icon','is-'+group.tone]">
                <component :is="group.icon" aria-hidden="true" />
              </span>
            </button>
          </div>

          <section class="pr-panel pr-section">
            <h2>待处理事项</h2>
            <div class="pr-queue-filters" aria-label="待处理事项分类">
              <button v-for="group in queueOptions" :key="group.id" type="button" class="pr-queue-filter"
                :class="{ 'is-selected':queueSelection===group.id }" :aria-pressed="queueSelection===group.id"
                @click="queueSelection=group.id">{{ group.title }} <span>{{ group.count }}</span></button>
            </div>
            <p v-if="!queueRows.length" class="pr-muted pr-compact-empty">当前分类没有记录。</p>
            <template v-else>
              <div class="pr-queue-row pr-queue-head" aria-hidden="true">
                <span>异常工单</span><span>支付渠道</span><span>涉及金额</span><span>当前状态</span><span>日期</span>
              </div>
              <ul class="pr-queue-list">
                <li v-for="row in queueRows" :key="row.id || row.kind+row.reference" class="pr-queue-row">
                  <div class="pr-queue-identity">
                    <button v-if="row.id" type="button" class="pr-link-button" :disabled="busy" @click="showCase(row.id)">
                      {{ titles[row.type] || '对账差错' }}
                    </button>
                    <strong v-else>{{ row.kind==='payout' ? '渠道出款等待银行入账' : '资金等待结算' }}</strong>
                    <span class="pr-muted pr-reference">{{ row.reference }}</span>
                    <small v-if="row.recheck_label && row.bucket!=='DONE'" class="pr-muted">{{ row.recheck_label }}</small>
                    <small v-for="gap in row.missing || []" :key="gap.source+gap.from" class="pr-warning-text">待补 {{ gapsText(gap) }}</small>
                    <small v-if="row.needs_timing" class="pr-muted">到账时限待核实</small>
                  </div>
                  <span class="pr-queue-channel">{{ row.channel }}</span>
                  <span class="pr-queue-amount pr-numeric">{{ row.expected!=null || row.actual!=null ? money(row.expected ?? row.actual,row.currency,true) : '—' }}</span>
                  <span class="pr-queue-state"><span :class="['pr-tag','is-'+(stateTones[row.bucket] || 'warning')]">
                    {{ row.bucket ? status[row.bucket] || row.bucket : '等待结算' }}
                  </span></span>
                  <span class="pr-queue-date pr-muted">
                    {{ row.due_at ? '预计 '+dateText(row.due_at) : caseDates.get(row.id) || row.date || '—' }}
                  </span>
                </li>
              </ul>
            </template>
          </section>

          <section aria-label="账单覆盖">
            <h2 class="pr-section-title">账单覆盖</h2>
            <div class="pr-coverage-grid">
              <article v-for="item in workday.source_status" :key="item.source" class="pr-panel pr-coverage">
                <div class="pr-between">
                  <h3>{{ sourceNames[item.source] }}</h3>
                  <span :class="['pr-tag',item.missing.length ? 'is-warning' : 'is-success']">
                    {{ item.missing.length ? '待补充' : '覆盖完整' }}
                  </span>
                </div>
                <div class="pr-coverage-lines">
                  <p v-if="item.covered.length" class="pr-muted">
                    已覆盖 {{ period(item.covered[0]) }}<template v-if="item.covered.length>1"> 等 {{ item.covered.length }} 段</template>
                  </p>
                  <p v-else class="pr-muted">暂无已登记区间</p>
                  <p v-if="item.missing.length" class="pr-warning-text">
                    待补 {{ period(item.missing[0]) }}<template v-if="item.missing.length>1"> 等 {{ item.missing.length }} 段</template>
                  </p>
                </div>
                <details v-if="item.covered.length || item.missing.length" class="pr-disclosure">
                  <summary>覆盖区间 <icon-down aria-hidden="true" /></summary>
                  <div class="pr-disclosure-body">
                    <p v-for="span in item.covered" :key="span.from">已覆盖 {{ period(span) }}</p>
                    <p v-for="span in item.missing" :key="span.from" class="pr-warning-text">待补充 {{ period(span) }}</p>
                  </div>
                </details>
              </article>
            </div>
          </section>
        </template>
      </section>

      <section v-else-if="tab==='bills'" class="pr-intake-layout" :class="{ 'is-supplement':supplementFor }">
        <article class="pr-panel pr-section pr-import">
          <div class="pr-between">
            <h2>{{ supplementFor ? '补传工单账单' : '账单导入' }}</h2>
            <a-button v-if="supplementFor" type="text" size="small"
              @click="supplementFor=''; resetFile(); tab='cases'">返回工单</a-button>
          </div>
          <div v-if="supplementFor" class="pr-import-context">
            <p class="pr-muted">工单 {{ active?.detail.reference }} · 导入后自动复查此工单。</p>
            <div v-if="availableSample" class="pr-actions">
              <a-button type="outline" size="small" :disabled="busy" @click="useSample">预览补充示例账单</a-button>
              <a-button type="text" size="small" @click="getSample">下载缺少的示例账单</a-button>
            </div>
          </div>
          <ol class="pr-import-steps">
            <li class="pr-import-step">
              <span class="pr-step-number" aria-hidden="true">1</span>
              <div>
                <h3>选择账单来源</h3>
                <div class="pr-source-options" role="group" aria-label="账单来源">
                  <button v-for="(label,key) in sourceNames" :key="key" type="button" class="pr-source-option"
                    :class="{ 'is-selected':source===key }" :aria-pressed="source===key" :disabled="busy"
                    @click="selectSource(key)">{{ label }}</button>
                </div>
              </div>
            </li>
            <li class="pr-import-step">
              <span class="pr-step-number" aria-hidden="true">2</span>
              <div>
                <h3>上传 CSV</h3>
                <div class="pr-upload">
                  <input :key="source" ref="fileInput" class="sr-only" type="file" accept=".csv,text/csv"
                    aria-label="CSV 文件" tabindex="-1" @change="resetFile" />
                  <icon-file aria-hidden="true" />
                  <div>
                    <strong>{{ file?.name || '选择要导入的账单文件' }}</strong>
                    <p v-if="!file" class="pr-muted">支持 CSV 格式</p>
                  </div>
                  <a-button type="outline" size="small" :disabled="busy" @click="chooseFile">{{ file ? '重新选择' : '选择 CSV' }}</a-button>
                </div>
              </div>
            </li>
            <li class="pr-import-step">
              <span class="pr-step-number" aria-hidden="true">3</span>
              <div>
                <div class="pr-between pr-step-heading">
                  <h3>预览账单</h3>
                  <a-button v-if="file" type="outline" size="small" :loading="busy && !preview" :disabled="busy" @click="inspect">预览 CSV</a-button>
                </div>
                <div v-if="preview?.samples.length" class="pr-table-scroll" tabindex="0" role="region" aria-label="CSV 样例表">
                  <table class="pr-table pr-preview">
                    <thead><tr><th v-for="column in preview.columns" :key="column">{{ column }}</th></tr></thead>
                    <tbody><tr v-for="(row,index) in preview.samples" :key="index">
                      <td v-for="(value,col) in row" :key="col">{{ value }}</td>
                    </tr></tbody>
                  </table>
                </div>
                <p v-else class="pr-muted">{{ preview ? '此文件没有流水行，可以登记为零笔账单。' : '选中文件后可预览列名和样例。' }}</p>
              </div>
            </li>
            <li class="pr-import-step">
              <span class="pr-step-number" aria-hidden="true">4</span>
              <div>
                <h3>字段映射</h3>
                <template v-if="preview">
                  <h4>必填字段</h4>
                  <div class="pr-form-grid">
                    <label v-for="key in preview.fields.slice(0,6)" :key="key" class="pr-field">
                      {{ fieldNames[key] || key }} <span class="pr-required" aria-hidden="true">*</span>
                      <select v-model="mapping[key]" required>
                        <option value="">选择 CSV 列</option>
                        <option v-for="column in preview.columns" :key="column">{{ column }}</option>
                      </select>
                    </label>
                  </div>
                  <details v-if="preview.fields.length>6" class="pr-disclosure">
                    <summary>可选字段 <icon-down aria-hidden="true" /></summary>
                    <div class="pr-disclosure-body pr-form-grid">
                      <label v-for="key in preview.fields.slice(6)" :key="key" class="pr-field">
                        {{ fieldNames[key] || key }}
                        <select v-model="mapping[key]">
                          <option value="">使用同名列或留空</option>
                          <option v-for="column in preview.columns" :key="column">{{ column }}</option>
                        </select>
                      </label>
                    </div>
                  </details>
                </template>
                <p v-else class="pr-muted">完成预览后，将 CSV 列对应到系统字段。</p>
              </div>
            </li>
            <li class="pr-import-step">
              <span class="pr-step-number" aria-hidden="true">5</span>
              <div>
                <h3>确认账单范围</h3>
                <template v-if="preview">
                  <div class="pr-form-grid">
                    <label class="pr-field">账单渠道<input v-model="declared.channel" /></label>
                    <label class="pr-field">账单币种<input v-model="declared.currency" maxlength="3" /></label>
                    <label class="pr-field">账单开始日期<input v-model="declared.from" type="date" /></label>
                    <label class="pr-field">账单结束日期<input v-model="declared.to" type="date" /></label>
                  </div>
                  <p class="pr-muted">以账单声明的日期为准，包含零交易日。</p>
                  <a-button type="primary" :disabled="busy || preview.fields.slice(0,6).some(key=>!mapping[key])"
                    @click="upload">{{ supplementFor ? '上传并复查原工单' : '确认范围并导入' }}</a-button>
                </template>
                <p v-else class="pr-muted">预览账单后可填写渠道、币种和覆盖日期。</p>
              </div>
            </li>
          </ol>
        </article>

        <article v-if="!supplementFor" class="pr-panel pr-section pr-run-panel">
          <h2>执行对账</h2>
          <div class="pr-form-grid">
            <label class="pr-field">对账渠道<input v-model="scope.channel" /></label>
            <label class="pr-field">对账币种<input v-model="scope.currency" maxlength="3" /></label>
            <label class="pr-field">账期开始<input v-model="scope.from" type="date" /></label>
            <label class="pr-field">账期结束<input v-model="scope.to" type="date" /></label>
            <label class="pr-field">结算日历
              <select v-model="scope.calendar_profile">
                <option :value="undefined">原有自然日规则</option>
                <option value="synthetic-business-days-v1">合成工作日规则</option>
              </select>
            </label>
            <label class="pr-field pr-span-all">观察截止时间（本机时间）<input v-model="observation" type="datetime-local" /></label>
          </div>
          <div class="pr-between pr-file-heading">
            <h3>已登记账单</h3>
            <span class="pr-muted">已选 {{ selectedFiles.length }} 份</span>
          </div>
          <p v-if="!board.files.length" class="pr-muted">导入后可在这里选择本批次的账单。</p>
          <ul v-else class="pr-file-list">
            <li v-for="item in board.files" :key="item.source+item.hash">
              <label>
                <input v-model="selectedFiles" type="checkbox" :value="item.source+':'+item.hash" />
                <span><strong>{{ item.name }}</strong><small>{{ sourceNames[item.source] }}</small></span>
              </label>
            </li>
          </ul>
          <a-button type="primary" long :disabled="busy || !selectedFiles.length" @click="reconcile">开始对账</a-button>
        </article>
      </section>

      <section v-else class="pr-cases-layout">
        <aside class="pr-panel pr-case-rail" aria-label="工单列表">
          <div class="pr-case-controls">
            <label class="pr-field">对账批次
              <select v-model="current" :disabled="busy || !board.runs.length"
                @change="page=0; active=undefined; action(refresh)">
                <option v-if="!board.runs.length" value="">暂无批次</option>
                <option v-for="item in board.runs" :key="item.id" :value="item.id">
                  {{ dateText(item.created_at) }} · {{ item.id.slice(0,7) }}
                </option>
              </select>
            </label>
            <a-input v-model="filter" allow-clear :input-attrs="{ 'aria-label':'筛选工单' }" placeholder="搜索异常、编号、渠道或状态">
              <template #prefix><icon-filter aria-hidden="true" /></template>
            </a-input>
            <div class="pr-between">
              <span class="pr-muted">当前显示 {{ cases.length }} 条工单</span>
              <a-button v-if="featured" size="mini" type="text" :disabled="busy" @click="action(viewFeatured)">查看手续费示例</a-button>
            </div>
          </div>
          <div v-if="(run?.case_count || 0)>500" class="pr-case-pagination">
            <a-button size="small" :disabled="!page || busy" @click="page--; action(refresh)">上一页</a-button>
            <span>第 {{ page+1 }} 页</span>
            <a-button size="small" :disabled="(page+1)*500>=run?.case_count || busy" @click="page++; action(refresh)">下一页</a-button>
          </div>
          <ul v-if="cases.length" class="pr-case-list">
            <li v-for="item in cases" :key="item.id">
              <button type="button" class="case pr-case-button" :class="{ 'is-selected':item.id===active?.id }"
                :aria-pressed="item.id===active?.id" :disabled="busy" @click="selectCase(item.id)">
                <strong>{{ titles[item.type] || '对账差错' }}</strong>
                <span class="pr-case-line">
                  <span class="pr-muted">{{ item.channel }}</span>
                  <b class="pr-numeric">{{ money(item.expected ?? item.actual,item.currency,true) }}</b>
                </span>
                <span class="pr-case-line">
                  <span class="pr-muted pr-reference" :title="item.id">工单 {{ item.id.slice(0,8) }} · {{ item.reference }}</span>
                  <span :class="['pr-tag','is-'+(stateTones[item.state] || 'neutral')]">{{ status[item.state] || item.state }}</span>
                </span>
              </button>
            </li>
          </ul>
          <div v-else class="pr-rail-empty">
            <p class="pr-muted">{{ board.runs.length ? '当前没有符合条件的工单。' : '导入账单并完成对账后，差错会显示在这里。' }}</p>
            <a-button v-if="!board.runs.length" type="text" size="small" @click="tab='bills'">前往账单管理</a-button>
          </div>
        </aside>

        <article v-if="active" id="investigation-detail" class="pr-case-detail" :inert="busy" :aria-busy="busy">
          <section class="pr-panel pr-section">
            <div class="pr-between pr-case-title">
              <div>
                <h2>{{ titles[active.detail.type] || '对账差错' }}</h2>
                <p class="pr-muted">{{ active.detail.channel }} · 工单编号 <abbr :title="active.id">{{ active.id.slice(0,8) }}</abbr>
                  · 业务编号 {{ active.detail.reference }}</p>
              </div>
              <span :class="['pr-tag','is-'+(stateTones[active.state] || 'neutral')]">{{ status[active.state] || active.state }}</span>
            </div>
            <dl class="pr-amount-grid" aria-label="工单金额概览">
              <div v-for="(key,index) in ['expected','actual','difference']" :key="key">
                <dt>{{ amountLabels[index] }}</dt>
                <dd :class="{ 'pr-danger-text':key==='difference' && active.detail[key]!=null && active.detail[key]!==0 }">
                  {{ overviewAmount(key) }}
                </dd>
              </div>
            </dl>
          </section>

          <section class="pr-panel pr-section pr-conclusion">
            <h2><icon-file aria-hidden="true" /> 调查结论</h2>
            <a-alert v-if="currentFollowup?.ambiguous" type="warning" show-icon>
              金额相符，但资金归属不唯一，需要人工核查。
            </a-alert>
            <p v-if="active.report" class="pr-conclusion-text">{{ active.report.conclusion }}</p>
            <p v-else class="pr-muted">{{ description(active.detail) || '等待调查结果。' }}</p>
            <div v-if="knownRecords.length" class="pr-conclusion-group">
              <h3>已核实事实</h3>
              <ul class="pr-facts">
                <li v-for="record in knownRecords" :key="record.kind+record.id">
                  {{ recordKind[record.kind] || '业务记录' }} {{ record.id }}<template v-if="record.amount!=null">
                    · {{ money(record.amount,record.currency || active.detail.currency) }}
                  </template>
                </li>
              </ul>
            </div>
            <div v-if="active.recheck" class="pr-recheck">
              <h3>{{ active.state==='RESOLVED' && active.recheck.outcome==='MATCHED' ? '已确认新批次匹配' : active.recheck.label }}</h3>
              <p class="pr-muted">新批次 {{ active.recheck.run.slice(0,8) }} · 原批次 {{ active.run.slice(0,8) }}</p>
              <p v-for="finding in active.recheck.findings" :key="finding.type+finding.basis">
                {{ titles[finding.type] || finding.type }} · 应计 {{ money(finding.expected,finding.currency) }}
                · 实际 {{ money(finding.actual,finding.currency) }}
              </p>
              <p v-if="active.recheck.matched_amount!=null">新批次匹配 {{ money(active.recheck.matched_amount,active.detail.currency) }}</p>
            </div>
            <div v-if="openCaseGaps.length || currentFollowup?.ambiguous || active.detail.needs_timing || active.report?.unresolved?.length"
              class="pr-conclusion-group">
              <h3>尚未确认事项</h3>
              <ul class="pr-facts">
                <li v-for="gap in openCaseGaps" :key="gap.source+gap.from">待补 {{ gapsText(gap) }}</li>
                <li v-for="item in active.report?.unresolved || []" :key="item">{{ item }}</li>
                <li v-if="active.detail.needs_timing">到账时限待核实</li>
                <li v-if="currentFollowup?.ambiguous">核对银行参考号或补充凭证，明确资金归属。</li>
              </ul>
            </div>
          </section>

          <PayReconConversation :key="active.id" :case-id="active.id" :version="active.version" :case-state="active.state"
            :has-payout="active.detail.records?.[0]?.kind==='payout' && active.detail.records[0].amount>0"
            @evidence="conversationEvidence=$event"
            @reviewed="action(async()=>{if(active)await open(active.id);await refresh()})" />

          <section class="pr-panel pr-section">
            <h2><icon-storage aria-hidden="true" /> 资金证据</h2>
            <div v-if="availableBankEvidence.length" class="pr-table-scroll" tabindex="0" role="region" aria-label="银行流水证据表">
              <table class="pr-table pr-bank-table">
                <thead><tr><th>银行流水编号</th><th>金额</th><th>币种</th><th>交易时间</th><th>关联出款</th><th>证据状态</th></tr></thead>
                <tbody>
                  <tr v-for="row in availableBankEvidence" :key="row.reference">
                    <td>
                      <button v-if="row.evidenceId" type="button" class="pr-link-button" :disabled="busy"
                        @click="action(()=>showEvidence(row.evidenceId!))">{{ row.reference }}</button>
                      <span v-else>{{ row.reference }}</span>
                    </td>
                    <td class="pr-numeric">{{ row.amountText }}</td><td>{{ row.currency || '—' }}</td>
                    <td>{{ dateText(row.time) }}</td>
                    <td>{{ row.state==='candidate' && row.payouts.length ? '候选 ' : '' }}{{ row.payouts.join('、') || '—' }}</td>
                    <td><span :class="['pr-tag','is-'+bankEvidenceTones[row.state]]">{{ bankEvidenceLabels[row.state] }}</span></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="pr-muted">当前工单暂无可核对的银行流水。</p>
            <div v-if="excludedBankEvidence.length" class="pr-evidence-exclusions">
              <h3>已排除流水</h3>
              <div v-for="row in excludedBankEvidence" :key="row.reference" class="pr-excluded-row">
                <div class="pr-between">
                  <button v-if="row.evidenceId" type="button" class="pr-link-button" :disabled="busy"
                    @click="action(()=>showEvidence(row.evidenceId!))">{{ row.reference }}</button>
                  <strong v-else>{{ row.reference }}</strong>
                  <span class="pr-numeric">{{ row.amountText }}</span>
                </div>
                <p class="pr-muted">{{ row.reason }}</p>
              </div>
            </div>
            <details v-if="statementLinks.length || active.report?.calculation" class="pr-disclosure">
              <summary>原始凭证与计算过程 <icon-down aria-hidden="true" /></summary>
              <div class="pr-disclosure-body">
                <ul v-if="statementLinks.length" class="pr-statement-links">
                  <li v-for="item in statementLinks" :key="item.id">
                    <button type="button" class="pr-link-button" :disabled="busy" @click="action(()=>showEvidence(item.id))">
                      {{ item.reference }} · {{ sourceNames[item.source] || item.source }} · 第 {{ item.row }} 行
                    </button>
                    <small v-if="!item.id.startsWith('R:')" class="pr-muted">{{ item.id }}</small>
                  </li>
                </ul>
                <details v-if="active.report?.calculation" class="pr-disclosure">
                  <summary>资金复算记录 <icon-down aria-hidden="true" /></summary>
                  <div class="pr-disclosure-body"><pre class="pr-code">{{ JSON.stringify(active.report.calculation,null,2) }}</pre></div>
                </details>
              </div>
            </details>
          </section>

          <section class="pr-panel pr-section pr-human-review">
            <h2><icon-edit aria-hidden="true" /> 人工处理</h2>
            <p v-if="active.human_review" class="pr-muted">人工裁决 · {{ active.human_review.root_cause }} · {{ active.human_review.evidence_ids.join(', ') }}</p>
            <div class="pr-actions">
              <a-button v-if="!hasBlockingGap && ['NEW','INVESTIGATING','WAITING_FOR_DATA','PENDING_REVIEW'].includes(active.state)"
                :type="active.state==='NEW' ? 'primary' : 'outline'" :disabled="busy" @click="investigate">
                {{ active.state==='INVESTIGATING' ? '检查任务' : '开始调查' }}
              </a-button>
              <a-button v-if="workday?.run===active.run && active.state!=='INVESTIGATING' && active.recheck?.outcome!=='MATCHED'"
                type="outline" :disabled="busy" @click="beginSupplement">补传账单</a-button>
            </div>
            <div v-if="needsReopen || !['RESOLVED','FALSE_POSITIVE'].includes(active.state)" class="pr-review-fields">
              <details v-if="active.report" class="pr-disclosure">
                <summary>更正根因（可选） <icon-down aria-hidden="true" /></summary>
                <div class="pr-disclosure-body pr-form-grid">
                  <label class="pr-field">更正根因<input v-model="correction" placeholder="填写报告中的根因代码" /></label>
                  <label v-if="correction" class="pr-field">复核证据编号<input v-model="cited" placeholder="例如 E1,E3" /></label>
                </div>
              </details>
              <label class="pr-field">
                人工复核记录
                <textarea v-model="note" rows="3" placeholder="记录核实后的资金归属、引用的凭证或后续处理原因。" />
              </label>
              <div class="pr-actions pr-review-actions">
                <a-button v-if="active.recheck?.outcome==='MATCHED' && !['RESOLVED','FALSE_POSITIVE'].includes(active.state)"
                  type="primary" :disabled="busy || !note.trim()" @click="reviewRecheck('RESOLVED')">确认匹配并关单</a-button>
                <a-button v-if="needsReopen" type="outline" :disabled="busy || !note.trim()"
                  @click="reviewRecheck('NEW')">重新打开复核</a-button>
                <a-button v-if="!hasBlockingGap && (active.state==='PENDING_REVIEW' || (active.state==='WAITING_FOR_DATA' && correction && cited))"
                  type="primary" :disabled="busy || !note.trim()" @click="review('CONFIRMED')">确认根因</a-button>
                <a-button v-if="active.recheck?.outcome!=='MATCHED' && ['WAITING_FOR_DATA','PENDING_REVIEW'].includes(active.state)"
                  type="outline" :disabled="busy || !note.trim()" @click="review('FALSE_POSITIVE')">标记误报</a-button>
                <a-button v-if="canCloseConfirmed" type="primary" :disabled="busy || !note.trim()"
                  @click="review('RESOLVED')">关闭工单</a-button>
              </div>
            </div>
          </section>

          <details class="pr-panel pr-section pr-disclosure pr-extra">
            <summary>其他详情 <icon-down aria-hidden="true" /></summary>
            <div class="pr-disclosure-body">
              <template v-if="active.report">
                <details class="pr-disclosure">
                  <summary>Agent 执行步骤 <icon-down aria-hidden="true" /></summary>
                  <div class="pr-disclosure-body">
                    <p v-for="step in active.report.plan?.history || []" :key="step.id+step.status">
                      {{ tasks[step.query] || step.query }} · {{ outcomes[step.status] || step.status }}
                    </p>
                    <p v-for="step in active.report.followups || []" :key="step.tool">
                      {{ step.reason==='payout_without_deposit' ? '追加核对批次与结算明细。' : step.reason+' → '+step.tool }}
                    </p>
                  </div>
                </details>
                <details v-if="active.report.lifecycle?.length" class="pr-disclosure">
                  <summary>支付生命周期 <icon-down aria-hidden="true" /></summary>
                  <div class="pr-disclosure-body">
                    <p v-for="item in active.report.lifecycle" :key="item.entity+item.time">{{ dateText(item.time) }} · {{ item.event }} · {{ item.entity }}</p>
                  </div>
                </details>
                <details v-if="active.report.edges?.length" class="pr-disclosure">
                  <summary>资金关联关系 <icon-down aria-hidden="true" /></summary>
                  <ul class="pr-disclosure-body pr-facts">
                    <li v-for="item in active.report.edges" :key="item.join('|')">{{ item[0] }} → {{ item[1] }} · {{ item[2] }}</li>
                  </ul>
                </details>
                <details class="pr-disclosure">
                  <summary>完整调查报告 <icon-down aria-hidden="true" /></summary>
                  <div class="pr-disclosure-body"><pre class="pr-code">{{ JSON.stringify(active.report,null,2) }}</pre></div>
                </details>
              </template>
              <details v-if="active.report_history?.length" class="pr-disclosure">
                <summary>历史报告和证据 <icon-down aria-hidden="true" /></summary>
                <div class="pr-disclosure-body">
                  <div v-for="previous in active.report_history" :key="previous.version">
                    <p>批次 {{ previous.run?.slice(0,8) }} · {{ previous.conclusion }}</p>
                    <button v-for="item in previous.evidence" :key="item.id" type="button" class="pr-link-button"
                      :disabled="busy" @click="action(()=>showEvidence(item.id))">{{ item.document }} · 第 {{ item.row }} 行</button>
                  </div>
                </div>
              </details>
              <details class="pr-disclosure">
                <summary>操作记录 <icon-down aria-hidden="true" /></summary>
                <ul class="pr-disclosure-body pr-audit">
                  <li v-for="(item,index) in active.audit" :key="item.stamp+index">
                    <span class="pr-muted">{{ dateText(item.stamp) }} · {{ status[item.state] || item.state }}</span>
                    <p>{{ item.note }}</p>
                  </li>
                </ul>
              </details>
            </div>
          </details>
        </article>

        <div v-else class="pr-panel pr-empty pr-case-placeholder">
          <div class="pr-empty-icon"><icon-list aria-hidden="true" /></div>
          <h2>选择一个工单</h2>
          <p>查看资金差额、调查证据和处理动作。</p>
        </div>
      </section>
    </div>

    <a-drawer :visible="Boolean(originalRow)" title="原始凭证" width="min(560px, 100vw)" :footer="false"
      role="dialog" aria-label="原始凭证" aria-modal="true" unmount-on-close esc-to-close
      @cancel="originalRow=undefined">
      <PayReconEvidenceRow v-if="originalRow" :row="originalRow" />
    </a-drawer>
  </main>
</template>

<style src="./payrecon.css"></style>
