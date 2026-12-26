<script setup>
import { onMounted, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})

const loading = ref(false)
const error = ref('')
const items = ref([])
const stats = ref({ attempts: 0, success: 0, model_failed: 0, mp_failed: 0 })
const total = ref(0)

function formatTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString()
}

function candidateLabel(info) {
  if (!info || typeof info !== 'object') return '—'
  const title = String(info.title || '').trim()
  if (!title) return '—'
  const year = String(info.year || '').trim()
  const season = info.season
  let text = title
  if (year) text += `（${year}）`
  if (season !== null && season !== undefined && season !== '') text += ` 第${season}季`
  return text
}

function failedCount() {
  return Math.max(0, Number(stats.value.attempts || 0) - Number(stats.value.success || 0))
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const endpoint = `plugin/${props.pluginId}/history`
    const response = await props.api.get(endpoint)
    const payload = response?.data && Array.isArray(response.data.items) ? response.data : response
    items.value = Array.isArray(payload?.items) ? payload.items : []
    stats.value = payload?.stats && typeof payload.stats === 'object'
      ? { attempts: 0, success: 0, model_failed: 0, mp_failed: 0, ...payload.stats }
      : { attempts: 0, success: 0, model_failed: 0, mp_failed: 0 }
    total.value = Number(payload?.total || items.value.length)
  } catch (err) {
    console.error(err)
    error.value = '读取最近识别记录失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="ar-page">
    <style scoped>
      .ar-page { padding: 20px 24px; }
      .ar-page :deep(.v-card-text) { padding: 14px 16px; }
    </style>

    <div class="d-flex align-center ga-3 mb-4">
      <div>
        <div class="d-flex align-center ga-2">
          <span class="text-h6">最近识别记录</span>
        </div>
        <div class="text-caption text-medium-emphasis mt-1">
          仅保留最近 {{ total || 50 }} 条识别摘要；不记录密钥或完整提示词。
        </div>
      </div>
      <VSpacer />
      <VBtn color="primary" variant="tonal" prepend-icon="mdi-refresh" :loading="loading" @click="load">刷新</VBtn>
    </div>

    <VAlert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</VAlert>

    <VRow class="mb-4">
      <VCol cols="4">
        <VCard variant="tonal" class="pa-3">
          <div class="text-caption text-medium-emphasis">识别记录</div>
          <div class="text-h5 mt-1">{{ stats.attempts }}</div>
        </VCard>
      </VCol>
      <VCol cols="4">
        <VCard variant="tonal" color="success" class="pa-3">
          <div class="text-caption">成功</div>
          <div class="text-h5 mt-1">{{ stats.success }}</div>
        </VCard>
      </VCol>
      <VCol cols="4">
        <VCard variant="tonal" color="error" class="pa-3">
          <div class="text-caption">失败</div>
          <div class="text-h5 mt-1">{{ failedCount() }}</div>
        </VCard>
      </VCol>
    </VRow>

    <VCard variant="outlined">
      <div style="overflow-x: auto">
        <VTable density="comfortable" class="text-body-2">
          <thead>
            <tr>
              <th class="text-no-wrap">时间</th>
              <th>媒体</th>
              <th>豆瓣 / TMDB</th>
              <th class="text-no-wrap">结果</th>
              <th class="text-no-wrap">耗时</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!items.length">
              <td colspan="5" class="text-center text-medium-emphasis py-6">
                {{ loading ? '读取中…' : '暂无识别记录' }}
              </td>
            </tr>
            <tr v-for="(item, index) in items" :key="`${item.time}-${index}`">
              <td class="text-no-wrap">{{ formatTime(item.time) }}</td>
              <td>
                <div class="font-weight-medium">{{ item.title || '（无标题）' }}</div>
                <div class="text-caption text-medium-emphasis">{{ item.source || '' }}</div>
              </td>
              <td>
                <div><span class="text-medium-emphasis">豆瓣：</span>{{ candidateLabel(item.douban) }}</div>
                <div><span class="text-medium-emphasis">TMDB：</span>{{ candidateLabel(item.tmdb) }}</div>
              </td>
              <td>
                <VChip size="small" :color="item.status === 'success' ? 'success' : 'error'">
                  {{ item.status === 'success' ? '成功' : '失败' }}
                </VChip>
              </td>
              <td class="text-no-wrap">{{ item.duration_ms }} ms</td>
            </tr>
          </tbody>
        </VTable>
      </div>
    </VCard>
  </div>
</template>
