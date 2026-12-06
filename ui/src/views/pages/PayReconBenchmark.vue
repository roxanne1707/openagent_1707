<script setup lang="ts">
import measured from './payrecon-benchmark.json'

type Arm = {
  id:string; label:string; n:number; joint:number; evidence:number; wrong_conclusion:number
  false_confirmation:number; p50_ms:number; p95_ms:number; tokens:number|null; tools:number
}
type Holdout = {
  heldout_cases:number; repeats:number; model:string; arms:Arm[]
  scenarios:{id:string; label:string; arms:{id:string; passed:number; runs:number}[]}[]
}
const reports = import.meta.glob<{default:Holdout}>('./payrecon-phase3.json',{eager:true})
const holdout = reports['./payrecon-phase3.json']?.default

const fraction = (passed:number, total:number) => `${passed}/${total}`
const pct = (passed:number, total:number) => `${(100 * passed / total).toFixed(1)}%`
const seconds = (ms:number) => (ms / 1000).toFixed(3)
</script>

<template>
  <main class="results bg-gray-50 text-gray-900">
    <div class="results-content">
    <header class="results-header">
      <div class="results-title">
        <a-avatar :size="32" class="shrink-0 bg-blue-700" aria-hidden="true"><icon-experiment :size="18" /></a-avatar>
        <h1>PayRecon 评测记录</h1>
      </div>
      <RouterLink to="/payrecon" class="return-link"><icon-left aria-hidden="true" /> 返回对账工作台</RouterLink>
    </header>
    <section v-if="holdout" class="results-panel" aria-labelledby="holdout-title">
      <h2 id="holdout-title">银行未见单笔入账 · 留出集调查</h2>
      <p>同一个起始症状，六种真实情况。使用 {{ holdout.heldout_cases }} 个合成留出工单，两组本地模型各重复 {{ holdout.repeats }} 次。</p>
      <p>严格通过要求处置、原始凭证、关键核查项和金额全部符合真值，证据不足时保留人工复核。</p>
      <p class="scroll-hint">可横向滑动表格，查看证据、耗时和成本。</p>
      <div class="table-scroll" tabindex="0" role="region" aria-label="调查方法对比">
        <table>
          <thead><tr><th scope="col">调查方法</th><th scope="col">严格通过</th><th scope="col">证据完整</th><th scope="col">错判根因 / 误确认</th><th scope="col">P50 / P95 秒</th><th scope="col">平均 Token / 工具次数</th></tr></thead>
          <tbody>
            <tr v-for="arm in holdout.arms" :key="arm.id">
              <th scope="row">{{ arm.label }}</th>
              <td><strong>{{ pct(arm.joint,arm.n) }}</strong> <small>{{ fraction(arm.joint,arm.n) }}</small></td>
              <td>{{ fraction(arm.evidence,arm.n) }}</td>
              <td>{{ arm.wrong_conclusion }} / {{ arm.false_confirmation }}</td>
              <td>{{ seconds(arm.p50_ms) }} / {{ seconds(arm.p95_ms) }}</td>
              <td>{{ arm.tokens ?? '未取得' }} / {{ arm.tools }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <h3>按真实情况查看</h3>
      <div class="table-scroll" tabindex="0" role="region" aria-label="六种情况的严格通过数">
        <table>
          <thead><tr><th scope="col">真实情况</th><th v-for="arm in holdout.arms" :key="arm.id" scope="col">{{ arm.label }}</th></tr></thead>
          <tbody>
            <tr v-for="scenario in holdout.scenarios" :key="scenario.id">
              <th scope="row">{{ scenario.label }}</th>
              <td v-for="arm in scenario.arms" :key="arm.id">{{ fraction(arm.passed,arm.runs) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <details>
        <summary>查看评分与成本口径</summary>
        <p>错判根因统计错误的确定性结论。误确认统计错误提出可确认匹配或自动改动工单的次数。</p>
        <p>调查延迟从样本导入完成后开始计时。Token 均值使用有完整模型用量的回合。本实验使用 {{ holdout.model }}，只处理合成工单。</p>
      </details>
    </section>
    <details class="previous results-panel" :open="!holdout">
      <summary>首轮对账和 Agent 实验</summary>
      <p>{{ measured.payments.toLocaleString() }} 笔合成支付 · 种子 {{ measured.seed }} · 对账分类 Macro-F1 {{ measured.macro_f1 }}</p>
      <p>本地模型调查采用三个留出工单，每个配置重复两次。</p>
      <div class="table-scroll" tabindex="0" role="region" aria-label="首轮 Agent 实验">
        <table>
          <thead><tr><th scope="col">配置</th><th scope="col">根因命中</th><th scope="col">平均 Token</th><th scope="col">平均秒数</th></tr></thead>
          <tbody>
            <tr v-for="arm in measured.arms" :key="arm.arm">
              <th scope="row">{{ arm.arm }}</th><td>{{ arm.correct }} / {{ arm.runs }}</td><td>{{ arm.tokens }}</td><td>{{ arm.seconds }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
    </div>
  </main>
</template>

<style scoped>
.results { width: 100%; height: 100%; min-width: 0; overflow: auto; padding: 24px; }
.results-content { max-width: 1440px; margin-inline: auto; }
.results-header, .results-title, .return-link { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.results-header { justify-content: space-between; margin-bottom: 24px; }
.return-link { color: rgb(var(--primary-6)); }
.return-link:hover { color: rgb(var(--primary-7)); }
h1 { font-size: 18px; line-height: 26px; font-weight: 600; }
h2 { font-size: 16px; line-height: 24px; font-weight: 600; }
h3 { margin-top: 20px; font-size: 14px; line-height: 22px; font-weight: 600; }
p { margin: 6px 0; color: var(--color-text-2); }

.results-panel {
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
}

.table-scroll { overflow-x: auto; margin: 12px 0; border: 1px solid var(--color-border-2); border-radius: 8px; }
.table-scroll:focus-visible, summary:focus-visible, .return-link:focus-visible {
  outline: 2px solid rgb(var(--primary-6));
  outline-offset: 2px;
}

table { width: 100%; font-variant-numeric: tabular-nums; }
thead { background: var(--color-fill-1); color: var(--color-text-2); }
th,td { padding: 9px 12px; text-align: left; border-bottom: 1px solid var(--color-border-2); white-space: nowrap; }
thead th { font-weight: 500; }
tbody th { font-weight: 600; }
tbody tr:last-child > * { border-bottom: 0; }
small { color: var(--color-text-2); white-space: nowrap; }
details { margin-top: 12px; }
summary { cursor: pointer; font-weight: 600; }
.previous { margin-top: 16px; }
.scroll-hint { display: none; }

@media (max-width: 680px) {
  .results, .results-panel { padding: 16px; }
  .scroll-hint { display: block; }
  th:first-child { position: sticky; left: 0; border-right: 1px solid var(--color-border-2); background: var(--color-bg-2); }
  thead th:first-child { background: var(--color-fill-1); }
}
</style>
