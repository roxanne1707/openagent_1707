<script setup lang="ts">
import measured from './payrecon-benchmark.json'
import independent from './payrecon-independent.json'

const arms = independent.arms
const families = Object.keys(arms[0].by_family) as Array<keyof (typeof arms)[number]['by_family']>
const hybrid = arms.find(a => a.id === 'B4')!
const dynamic = arms.find(a => a.id === 'B3')!
const tokenReduction = ((1 - hybrid.tokens / dynamic.tokens) * 100).toFixed(2)
const challenge = independent.targeted
const scenarios = Object.keys(challenge[0].by_family) as Array<keyof (typeof challenge)[number]['by_family']>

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
    <section class="results-panel" aria-labelledby="independent-title">
      <h2 id="independent-title">独立评测 · {{ hybrid.cases }} 个合成工单</h2>
      <p>每个工单用五种方法各执行一次，所有轮次均符合预期才算通过。评测版本 {{ independent.source }}。</p>
      <div class="facts">
        <div>混合路由严格通过<strong>{{ fraction(hybrid.passed_every_repeat,hybrid.cases) }}</strong></div>
        <div>相比全动态节省 Token<strong>{{ tokenReduction }}%</strong></div>
        <div>独立安全检查<strong>{{ fraction(independent.safety.passed,independent.safety.cases) }}</strong></div>
      </div>
      <p class="scroll-hint">表格可左右滑动</p>
      <div class="table-scroll" tabindex="0" role="region" aria-label="独立评测方法对比">
        <table>
          <thead><tr><th scope="col">调查方法</th><th scope="col">严格通过</th><th scope="col">无效确认建议</th>
            <th scope="col">必需凭证</th><th scope="col">P50 / P95 秒</th><th scope="col">模型调用</th><th scope="col">总 Token</th></tr></thead>
          <tbody>
            <tr v-for="arm in arms" :key="arm.id" :class="{highlight:arm.id==='B4'}">
              <th scope="row">{{ arm.label }}</th>
              <td>{{ fraction(arm.passed_every_repeat,arm.cases) }}</td><td>{{ arm.wrong_confirmation_runs }}</td>
              <td>{{ fraction(arm.hit_receipts,arm.required_receipts) }}</td>
              <td>{{ seconds(arm.case_p50_ms) }} / {{ seconds(arm.case_p95_ms) }}</td>
              <td>{{ arm.model_calls }}</td><td>{{ arm.tokens.toLocaleString('en-US') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p>本组固定查账全部通过且耗时最短。混合路由在 X75 的第二轮漏算合并金额，保留待核状态。此表保留修复前的原始结果。</p>
      <details>
        <summary>查看六类场景和判分口径</summary>
        <div class="table-scroll" tabindex="0" role="region" aria-label="独立评测分场景通过数">
          <table>
            <thead><tr><th scope="col">场景</th><th v-for="arm in arms" :key="arm.id" scope="col">{{ arm.label }}</th></tr></thead>
            <tbody><tr v-for="family in families" :key="family">
              <th scope="row">{{ family }}</th>
              <td v-for="arm in arms" :key="arm.id">{{ fraction(arm.by_family[family].strict,arm.by_family[family].runs) }}</td>
            </tr></tbody>
          </table>
        </div>
        <p>无效确认建议包括问题范围外的可审核候选。各组均未改写资金归属。耗时按工单累计，不含导入、消息排队和人工处理。安全检查单独计数。</p>
      </details>
    </section>
    <details class="results-panel">
      <summary>定向挑战 · {{ challenge[0].cases }} 个新工单与 X75 复测</summary>
      <p>修复后，X75 的合并金额复算通过 {{ fraction(independent.regression.passed, independent.regression.cases) }} 次。以下挑战单独计分，侧重固定流程不擅长的任务。</p>
      <div class="table-scroll" tabindex="0" role="region" aria-label="定向挑战结果">
        <table>
          <thead><tr><th scope="col">调查方法</th><th v-for="name in scenarios" :key="name" scope="col">{{ name }}</th>
            <th scope="col">总通过</th><th scope="col">P50 秒</th><th scope="col">总 Token</th></tr></thead>
          <tbody><tr v-for="arm in challenge" :key="arm.label">
            <th scope="row">{{ arm.label }}</th>
            <td v-for="name in scenarios" :key="name">{{ fraction(arm.by_family[name].strict,arm.by_family[name].runs) }}</td>
            <td>{{ fraction(arm.passed_every_repeat,arm.cases) }}</td><td>{{ seconds(arm.case_p50_ms) }}</td>
            <td>{{ arm.tokens.toLocaleString('en-US') }}</td>
          </tr></tbody>
        </table>
      </div>
      <p>混合路由能处理部分指定流水和追加复算问题。两种方法都未通过三道跨轮比较题，仍需人工核查。</p>
    </details>
    <details v-if="holdout" class="results-panel">
      <summary>历史评测 · {{ holdout.heldout_cases }} 个合成工单</summary>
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
    </details>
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
.facts { display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); margin: 18px 0; gap: 12px; }
.facts div { background: var(--color-fill-1); border-radius: 8px; padding: 14px 16px; color: var(--color-text-2); }
.facts strong { display: block; font-size: 24px; line-height: 32px; font-variant-numeric: tabular-nums; margin-top: 4px; color: var(--color-text-1); }
.highlight > * { background: rgb(var(--primary-1)); color: rgb(var(--primary-7)); }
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
  .facts { grid-template-columns: 1fr; gap: 4px; }
  .facts div { display: flex; align-items: center; justify-content: space-between; padding: 8px; }
  .facts strong { font-size: 18px; margin: 0; }
  .results, .results-panel { padding: 16px; }
  .scroll-hint { display: block; }
  th:first-child { position: sticky; left: 0; border-right: 1px solid var(--color-border-2); background: var(--color-bg-2); }
  thead th:first-child { background: var(--color-fill-1); }
}
</style>
