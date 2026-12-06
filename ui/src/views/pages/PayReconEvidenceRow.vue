<script setup lang="ts">
import { statementFields, type OriginalStatementRow } from './payreconPresentation'

defineProps<{ row: OriginalStatementRow }>()
</script>

<template>
  <div class="pr-raw-evidence">
    <div class="pr-raw-file">
      <icon-file aria-hidden="true" />
      <div>
        <strong>{{ row.name }}</strong>
        <div class="pr-muted">CSV 第 {{ row.row }} 行</div>
      </div>
    </div>
    <dl class="pr-raw-fields">
      <div v-for="(value, field) in row.values" :key="field">
        <dt>{{ statementFields[field] || field }}</dt>
        <dd>{{ value || '—' }}</dd>
      </div>
    </dl>
  </div>
</template>
