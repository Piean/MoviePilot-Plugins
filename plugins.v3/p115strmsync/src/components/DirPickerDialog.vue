<script setup>
import { computed, reactive, watch } from 'vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  mode: { type: String, default: 'local' },
  initialPath: { type: String, default: '' },
  title: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'select'])

const state = reactive({
  loading: false,
  error: '',
  path: '/',
  parent: '',
  items: [],
  loaded: false,
  requestId: 0,
})

const visible = computed({
  get: () => props.modelValue,
  set: value => emit('update:modelValue', value),
})

const modeLabel = computed(() => props.mode === 'local' ? '本地目录' : '115 网盘目录')
const canGoUp = computed(() => Boolean(state.parent) && state.parent !== state.path && state.loaded && !state.loading)
const canConfirm = computed(() => state.loaded && !state.loading && Boolean(state.path))

function unwrap(response) {
  let current = response
  for (let i = 0; i < 4 && current && typeof current === 'object'; i += 1) {
    if (current.data && typeof current.data === 'object' && !Array.isArray(current.data)) {
      const nested = current.data
      if ('success' in nested || 'items' in nested) {
        current = nested
        continue
      }
    }
    break
  }
  return current
}

function messageOf(error) {
  const data = error?.response?.data || error?.data || error
  if (data && typeof data === 'object') {
    const message = data?.data?.message || data.message || data.detail
    if (message) return String(message)
  }
  return error?.message ? String(error.message) : '请求失败'
}

async function loadPath(path) {
  const requestId = ++state.requestId
  state.loading = true
  state.error = ''
  state.loaded = false
  state.items = []
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/browse_dir`, {
      path: String(path || '/'),
      is_local: props.mode === 'local',
    })
    if (requestId !== state.requestId) return
    const data = unwrap(response)
    if (!data || data.success === false) {
      state.error = String(data?.message || '读取目录失败')
      return
    }
    state.path = data.path || path || '/'
    state.parent = typeof data.parent === 'string' ? data.parent : ''
    state.items = Array.isArray(data.items) ? data.items : []
    state.loaded = true
  } catch (error) {
    if (requestId !== state.requestId) return
    state.error = messageOf(error)
  } finally {
    if (requestId === state.requestId) state.loading = false
  }
}

function openFromStart() {
  state.path = String(props.initialPath || '/') || '/'
  state.parent = ''
  state.items = []
  state.loaded = false
  state.error = ''
  loadPath(state.path)
}

watch(() => props.modelValue, value => {
  if (value) openFromStart()
})

function enter(item) {
  if (!item || !item.is_dir || state.loading) return
  loadPath(item.path)
}

function goUp() {
  if (!canGoUp.value) return
  loadPath(state.parent)
}

function goRoot() {
  loadPath('/')
}

function confirm() {
  if (!canConfirm.value) return
  emit('select', state.path)
  visible.value = false
}
</script>

<template>
  <VDialog v-model="visible" max-width="560">
    <VCard style="height: min(76vh, 660px); display: flex; flex-direction: column; overflow: hidden">
      <VCardTitle class="d-flex align-center ga-2 flex-shrink-0">
        <VIcon :icon="mode === 'local' ? 'mdi-folder-search-outline' : 'mdi-cloud-search-outline'" />
        <span>{{ title || `选择${modeLabel}` }}</span>
        <VSpacer />
        <VBtn icon="mdi-close" variant="text" size="small" title="关闭" @click="visible = false" />
      </VCardTitle>

      <div class="px-4 pb-2 flex-shrink-0">
        <div class="d-flex align-center ga-2">
          <VBtn
            icon="mdi-home-outline"
            size="small"
            variant="text"
            title="根目录"
            @click="goRoot"
          />
          <VBtn
            icon="mdi-arrow-up"
            size="small"
            variant="tonal"
            :disabled="!canGoUp"
            title="上一级"
            @click="goUp"
          />
          <VTextField
            :model-value="state.path"
            density="compact"
            hide-details
            readonly
            label="当前文件夹"
            style="flex: 1 1 auto; min-width: 0"
          />
          <VBtn
            icon="mdi-check"
            size="small"
            variant="tonal"
            color="primary"
            :disabled="!canConfirm"
            title="选择当前文件夹"
            @click="confirm"
          />
        </div>
      </div>

      <VAlert v-if="state.error" type="error" variant="tonal" density="compact" class="mx-4 mb-2 flex-shrink-0">
        {{ state.error }}
      </VAlert>

      <div style="flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 0 8px 8px">
        <div v-if="state.loading" class="d-flex align-center ga-2 text-medium-emphasis py-12 justify-center">
          <VProgressCircular indeterminate color="primary" size="22" />
          <span>正在读取文件夹…</span>
        </div>
        <div v-else-if="state.loaded && !state.items.length" class="text-center text-medium-emphasis py-12">
          当前文件夹没有子文件夹
        </div>
        <VList v-else-if="state.loaded" density="compact">
          <VListItem
            v-for="item in state.items"
            :key="item.path"
            :title="item.name"
            :subtitle="item.path"
            prepend-icon="mdi-folder-outline"
            @click="enter(item)"
          />
        </VList>
      </div>
    </VCard>
  </VDialog>
</template>
