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

function statusLabel(status) {
  if (status === 'success') return '成功'
  if (status === 'mp_failed') return 'MP 识别失败'
  return '模型失败'
}

function statusColor(status) {
  if (status === 'success') return 'success'
  if (status === 'mp_failed') return 'warning'
  return 'error'
}

function formatTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString()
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
  <div class="pa-4">
    <div class="d-flex align-center flex-wrap ga-2 mb-4">
      <div>
        <div class="text-h6">最近识别记录</div>
        <div class="text-caption text-medium-emphasis">
          仅保留最近 {{ total || 50 }} 条尝试摘要；不记录密钥或完整提示词，也不缓存识别结果。
        </div>
      </div>
      <VSpacer />
      <VBtn color="primary" variant="tonal" prepend-icon="mdi-refresh" :loading="loading" @click="load">
        刷新
      </VBtn>
    </div>

    <VAlert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</VAlert>

    <VRow class="mb-2">
      <VCol cols="6" sm="3">
        <VCard variant="tonal" class="pa-3">
          <div class="text-caption text-medium-emphasis">模型调用记录</div>
          <div class="text-h5">{{ stats.attempts }}</div>
        </VCard>
      </VCol>
      <VCol cols="6" sm="3">
        <VCard variant="tonal" color="success" class="pa-3">
          <div class="text-caption">成功</div>
          <div class="text-h5">{{ stats.success }}</div>
        </VCard>
      </VCol>
      <VCol cols="6" sm="3">
        <VCard variant="tonal" color="error" class="pa-3">
          <div class="text-caption">模型失败</div>
          <div class="text-h5">{{ stats.model_failed }}</div>
        </VCard>
      </VCol>
      <VCol cols="6" sm="3">
        <VCard variant="tonal" color="warning" class="pa-3">
          <div class="text-caption">MP 识别失败</div>
          <div class="text-h5">{{ stats.mp_failed }}</div>
        </VCard>
      </VCol>
    </VRow>

    <VCard variant="outlined">
      <div style="overflow-x: auto">
        <VTable density="compact" class="text-body-2">
          <thead>
            <tr>
              <th>时间</th>
              <th>媒体</th>
              <th>模型 / 尝试</th>
              <th>same_media</th>
              <th>豆瓣 / TMDB</th>
              <th>结果</th>
              <th>耗时</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!items.length">
              <td colspan="7" class="text-center text-medium-emphasis py-6">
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
                <div>{{ item.model_name || item.model_id || '模型' }}</div>
                <div class="text-caption text-medium-emphasis">
                  第 {{ item.model_index }} 个 / 尝试 {{ item.attempt }} / {{ item.max_attempts }}
                </div>
              </td>
              <td>
                <VChip v-if="item.same_media === true" size="small" color="success">true</VChip>
                <VChip v-else-if="item.same_media === false" size="small" color="error">false</VChip>
                <span v-else class="text-medium-emphasis">—</span>
              </td>
              <td>
                <div class="text-no-wrap">豆瓣：{{ item.douban_id || '—' }}</div>
                <div class="text-no-wrap">TMDB：{{ item.tmdb_id || '—' }}</div>
              </td>
              <td>
                <VChip size="small" :color="statusColor(item.status)">
                  {{ statusLabel(item.status) }}
                </VChip>
                <div v-if="item.reason && item.reason !== 'ok'" class="text-caption text-medium-emphasis mt-1">
                  {{ item.reason }}<span v-if="item.message">：{{ item.message }}</span>
                </div>
              </td>
              <td class="text-no-wrap">{{ item.duration_ms }} ms</td>
            </tr>
          </tbody>
        </VTable>
      </div>
    </VCard>
  </div>
</template>
