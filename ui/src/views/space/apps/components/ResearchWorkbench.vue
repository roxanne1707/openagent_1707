<script setup lang="ts">
import { ref } from 'vue'
import { get, post } from '@/utils/request'
import { getErrorMessage } from '@/utils/error'
import type { BaseResponse } from '@/models/base'

const props = defineProps<{ appId: string }>()
type Citation = { id: string; quote: string }
type Report = {
  status: string
  retrieval_strategy: string
  model: string
  completeness?: { items: { subject: string; attribute: string; status: string }[] } | null
  claims: { id: string; text: string; status: string; support: Citation[]; counter: Citation[] }[]
  evidence: Record<string, { dataset_id: string; document_id: string; segment_id: string; text: string }>
  execution: {
    plan: { tasks: { id: string; query: string; needs: string[] }[] }
    history: { id: string; status: string; reason?: string; replacement?: string }[]
    blocked: string[]; replans: number
  }
  model_calls: { role: string; ok: boolean; tokens: number | null; elapsed_ms: number }[]
  fallback: string[]
}
type Memory = { enabled: boolean; items: { slot: string; value: string }[] }
const visible = ref(false), busy = ref(false), memoryBusy = ref(false)
const question = ref(''), single = ref(false), message = ref('')
const report = ref<Report>(), memory = ref<Memory>(), selected = ref('')
const path = () => '/apps/' + props.appId + '/research'
const labels: Record<string, string> = { SUPPORTED: '证据支持', CONTRADICTED: '存在反证', INSUFFICIENT: '证据不足' }
const coverageLabels: Record<string, string> = { covered: '已回答', missing: '缺少答案', conflict: '来源冲突', needs_review: '待复核' }

async function loadMemory(body?: Record<string, string>) {
  memoryBusy.value = true
  try {
    const url = path() + '/memory'
    const response = body ? await post<BaseResponse<Memory>>(url, { body }) : await get<BaseResponse<Memory>>(url)
    memory.value = response.data
  } catch (err) { message.value = getErrorMessage(err, '记忆读取失败') }
  finally { memoryBusy.value = false }
}
async function open() {
  visible.value = true
  message.value = ''
  await loadMemory()
}
async function run() {
  if (busy.value || !question.value.trim()) return
  busy.value = true
  message.value = ''
  report.value = undefined
  selected.value = ''
  try {
    const response = await post<BaseResponse<Report>>(path(), { timeoutMs: 600000, body: { query: question.value.trim(), single: single.value } })
    report.value = response.data
    await loadMemory()
  } catch (err) { message.value = getErrorMessage(err, '研究请求失败') }
  finally { busy.value = false }
}
</script>
<template>
  <a-button size="small" @click="open">研究工作台</a-button>
  <a-modal v-model:visible="visible" title="知识库研究" :footer="false" width="min(820px, 94vw)">
    <div class="research-scroll">
      <label for="study-question">研究问题</label>
      <a-textarea id="study-question" v-model="question" :max-length="1500" placeholder="比较已绑定知识库中的两份方案，并引用原文" />
      <div class="controls">
        <a-checkbox v-model="single">单 Agent 对照</a-checkbox>
        <a-button type="primary" :loading="busy" :disabled="!question.trim()" @click="run">开始研究</a-button>
      </div>
      <p v-if="message" role="alert">{{ message }}</p>
      <template v-if="report">
        <h3>研究结论</h3>
        <small>{{ report.model }} · {{ report.retrieval_strategy }}</small>
        <section v-if="report.completeness">
          <h4>必答项核对</h4>
          <p v-for="item in report.completeness.items" :key="item.subject + item.attribute">
            {{ item.subject }} · {{ item.attribute }} · {{ coverageLabels[item.status] }}
          </p>
        </section>
        <article v-for="claim in report.claims" :key="claim.id">
          <strong>{{ claim.id }} · {{ labels[claim.status] }}</strong>
          <p>{{ claim.text }}</p>
          <button v-for="(refItem, i) in [...claim.support, ...claim.counter]" :key="i" class="citation" @click="selected = refItem.id">
            {{ refItem.id }} · {{ refItem.quote }}
          </button>
        </article>
        <details v-if="Object.keys(report.evidence).length">
          <summary>检索到的来源（{{ Object.keys(report.evidence).length }}）</summary>
          <button v-for="(source, id) in report.evidence" :key="id" class="citation" @click="selected = id">{{ id }} · {{ source.text.slice(0, 90) }}</button>
        </details>
        <article v-if="report.evidence[selected]">
          <strong>{{ selected }} · 原始片段</strong>
          <p>{{ report.evidence[selected].text }}</p>
          <router-link :to="{ name: 'space-datasets-documents-segments-list', params: { dataset_id: report.evidence[selected].dataset_id, document_id: report.evidence[selected].document_id } }">打开来源文档</router-link>
          <small>片段 {{ report.evidence[selected].segment_id }}</small>
        </article>
        <details><summary>任务与重规划（{{ report.execution.replans }} 次）</summary>
          <p v-for="task in report.execution.plan.tasks" :key="task.id">{{ task.id }} · {{ task.query }} <span v-if="task.needs.length">（依赖 {{ task.needs.join('、') }}）</span></p>
          <p v-for="(event, i) in report.execution.history" :key="i">{{ event.id }} · {{ event.status }} {{ event.reason }} {{ event.replacement }}</p>
          <p v-if="report.execution.blocked.length">未执行 {{ report.execution.blocked.join('、') }}</p>
        </details>
        <details><summary>模型调用（{{ report.model_calls.length }} 次）</summary>
          <p v-for="(call, i) in report.model_calls" :key="i">{{ call.role }} · {{ call.ok ? '完成' : '失败' }} · {{ call.elapsed_ms }} ms · {{ call.tokens ?? '未返回' }} tokens</p>
          <p v-if="report.fallback.length">降级步骤 {{ report.fallback.join('、') }}</p>
        </details>
      </template>
      <details v-if="memory"><summary>应用研究记忆</summary>
        <p v-if="!memory.enabled">长期记忆已关闭，可在应用配置中启用。</p>
        <template v-else>
          <div class="controls">
            <span>回复偏好</span>
            <a-button v-for="(name, key) in { concise: '简洁', detailed: '详细', table: '表格' }" :key="key" size="mini" :disabled="memoryBusy" @click="loadMemory({format: key})">{{ name }}</a-button>
          </div>
          <p v-for="row in memory.items" :key="row.slot">{{ row.slot }} · {{ row.value }}
            <a-button size="mini" :disabled="memoryBusy" @click="loadMemory({delete: row.slot})">删除</a-button>
          </p>
        </template>
      </details>
    </div>
  </a-modal>
</template>
<style scoped>
.research-scroll { max-height: 72vh; overflow-y: auto; padding: 0 6px 8px; }
.controls { display: flex; align-items: center; gap: 12px; margin: 12px 0; }
article, details { padding: 12px 0; border-top: 1px solid var(--color-border-2); }
p { margin: 6px 0; white-space: pre-line; }
summary, .citation { cursor: pointer; }
.citation, a { color: rgb(var(--primary-6)); text-align: left; display: block; }
small { display: block; color: var(--color-text-3); }
</style>
