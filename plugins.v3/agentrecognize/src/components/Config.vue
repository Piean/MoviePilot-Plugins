<script setup>
import { onBeforeUnmount, reactive } from 'vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close'])

const modeOptions = [
  { title: 'MP 失败后补充（推荐）', value: 'mp_fallback' },
  { title: 'AI 识别优先', value: 'ai_first' },
  { title: 'MP 标题语言不符时优化', value: 'mp_title_mismatch' },
]
const languageOptions = [
  { title: '中文', value: 'zh' },
  { title: 'English', value: 'en' },
]
const triggerOptions = [
  { title: '仅手动识别 / 手动整理', value: 'manual' },
  { title: '全部识别（含订阅自动化）', value: 'all' },
]
const providerOptions = [
  { title: 'DeepSeek', value: 'deepseek', webSearch: true, baseUrl: 'https://api.deepseek.com/v1' },
  { title: '智谱 BigModel', value: 'zhipu', webSearch: true, baseUrl: 'https://open.bigmodel.cn/api/paas/v4' },
  { title: 'OpenAI', value: 'openai', webSearch: true, baseUrl: 'https://api.openai.com/v1' },
  { title: '阿里云百炼 / 通义千问', value: 'dashscope', webSearch: true, baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { title: 'Kimi / Moonshot', value: 'moonshot', webSearch: true, baseUrl: 'https://api.moonshot.cn/v1' },
  { title: '自定义', value: 'custom', webSearch: false, baseUrl: '' },
]

let sequence = 0
const nextKey = () => `ar-model-${Date.now()}-${++sequence}`

function providerOption(value) {
  return providerOptions.find(item => item.value === value) || providerOptions[providerOptions.length - 1]
}

function inferProvider(baseUrl) {
  const url = String(baseUrl || '').toLowerCase()
  if (url.includes('deepseek.com')) return 'deepseek'
  if (url.includes('bigmodel.cn')) return 'zhipu'
  if (url.includes('api.openai.com')) return 'openai'
  if (url.includes('dashscope.aliyuncs.com')) return 'dashscope'
  if (url.includes('moonshot.cn') || url.includes('kimi.com')) return 'moonshot'
  return 'custom'
}

function safeTimeout(value) {
  if (value === undefined || value === null || value === '') return 60
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return 60
  return Math.max(1, Math.min(600, Math.trunc(parsed)))
}

function normalizeModel(item) {
  const value = item && typeof item === 'object' ? item : {}
  const oldBaseUrl = typeof value.base_url === 'string' ? value.base_url.trim() : ''
  const provider = providerOption(value.provider || inferProvider(oldBaseUrl))
  return {
    _uid: nextKey(),
    name: typeof value.name === 'string' ? value.name : '',
    enabled: value.enabled !== false,
    provider: provider.value,
    base_url: provider.value === 'custom' ? oldBaseUrl : (oldBaseUrl || provider.baseUrl),
    api_key: typeof value.api_key === 'string' ? value.api_key : '',
    model: typeof value.model === 'string' ? value.model : '',
    web_search: value.web_search === undefined
      ? provider.webSearch
      : Boolean(value.web_search) && provider.webSearch,
    timeout_seconds: safeTimeout(value.timeout_seconds),
  }
}

function initialModels() {
  const raw = props.initialConfig?.models
  if (Array.isArray(raw) && raw.length) return raw.map(normalizeModel)
  return [normalizeModel({ enabled: true, provider: 'deepseek', web_search: true })]
}

function safeRetry(value) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return 0
  return Math.max(0, Math.min(5, Math.trunc(parsed)))
}

function scopePathsText(value) {
  if (Array.isArray(value)) return value.join('\n')
  return typeof value === 'string' ? value : ''
}

const config = reactive({
  enabled: Boolean(props.initialConfig?.enabled),
  mode: ['ai_first', 'mp_fallback', 'mp_title_mismatch'].includes(props.initialConfig?.mode)
    ? props.initialConfig.mode
    : 'mp_fallback',
  language: props.initialConfig?.language === 'en' ? 'en' : 'zh',
  trigger_scope: props.initialConfig?.trigger_scope === 'all' ? 'all' : 'manual',
  scope_paths: scopePathsText(props.initialConfig?.scope_paths),
  retry_count: safeRetry(props.initialConfig?.retry_count),
  models: initialModels(),
})
const errors = reactive({ retry_count: '', models: {} })
const testStates = reactive({})
const testTimers = new Map()
const TEST_RESULT_HOLD_MS = 5000

function modelErrors(uid) {
  return errors.models[uid] || {}
}

function clearModelError(uid, field) {
  const fieldErrors = errors.models[uid]
  if (!fieldErrors) return
  delete fieldErrors[field]
  if (!Object.keys(fieldErrors).length) delete errors.models[uid]
}

function testStateOf(uid) {
  return testStates[uid] || { phase: 'idle', message: '' }
}

function testButtonText(uid) {
  const phase = testStateOf(uid).phase
  if (phase === 'success') return '成功'
  if (phase === 'failed') return '失败'
  if (phase === 'loading') return ''
  return '测试'
}

function testButtonColor(uid) {
  const phase = testStateOf(uid).phase
  if (phase === 'success') return 'success'
  if (phase === 'failed') return 'error'
  return 'primary'
}

function clearTestTimer(uid) {
  const timer = testTimers.get(uid)
  if (timer !== undefined) {
    clearTimeout(timer)
    testTimers.delete(uid)
  }
}

function clearTestState(uid) {
  clearTestTimer(uid)
  delete testStates[uid]
}

function resetTestStateLater(uid) {
  clearTestTimer(uid)
  testTimers.set(uid, window.setTimeout(() => {
    delete testStates[uid]
    testTimers.delete(uid)
  }, TEST_RESULT_HOLD_MS))
}

function onFieldChange(uid, field) {
  clearModelError(uid, field)
  clearTestState(uid)
}

function onProviderChange(uid, providerValue) {
  const target = config.models.find(item => item._uid === uid)
  if (!target) return
  const provider = providerOption(providerValue)
  target.provider = provider.value
  target.base_url = provider.value === 'custom' ? '' : provider.baseUrl
  target.web_search = provider.webSearch
  clearTestState(uid)
  clearModelError(uid, 'provider')
  clearModelError(uid, 'base_url')
}

function pickTestResult(response) {
  let current = response
  for (let depth = 0; depth < 4 && current && typeof current === 'object'; depth += 1) {
    const nested = current.data
    if (nested && typeof nested === 'object' && typeof nested.success === 'boolean') {
      current = nested
      continue
    }
    if (typeof current.success === 'boolean') return current
    if (nested && typeof nested === 'object') {
      current = nested
      continue
    }
    break
  }
  return null
}

function testErrorMessage(error) {
  const data = error?.response?.data || error?.data || error
  if (data && typeof data === 'object') {
    const message = data?.data?.message || data.message || data.detail
    if (message) return String(message)
  }
  return error?.message ? String(error.message) : '测试请求失败'
}

function clearEnabledErrors() {
  for (const uid of Object.keys(errors.models)) {
    delete errors.models[uid].enabled
    if (!Object.keys(errors.models[uid]).length) delete errors.models[uid]
  }
}

function onEnabledChange(uid, value) {
  const target = config.models.find(item => item._uid === uid)
  if (target) target.enabled = Boolean(value)
  clearTestState(uid)
  if (value) clearEnabledErrors()
  else if (errors.models[uid]) delete errors.models[uid]
}

function isValidUrl(value) {
  try {
    const parsed = new URL(String(value || '').trim())
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.host)
  } catch {
    return false
  }
}

function addModel() {
  config.models.push(normalizeModel({ enabled: true, provider: 'deepseek', web_search: true }))
}

function removeModel(index) {
  if (config.models.length <= 1) return
  const [removed] = config.models.splice(index, 1)
  if (removed && errors.models[removed._uid]) delete errors.models[removed._uid]
  if (removed) clearTestState(removed._uid)
}

function moveModel(index, offset) {
  const target = index + offset
  if (target < 0 || target >= config.models.length) return
  const [item] = config.models.splice(index, 1)
  config.models.splice(target, 0, item)
}

function validate() {
  let valid = true
  errors.retry_count = ''
  for (const uid of Object.keys(errors.models)) delete errors.models[uid]

  if (!config.models.some(item => item.enabled) && config.models.length) {
    errors.models[config.models[0]._uid] = { enabled: '至少启用一个模型' }
    valid = false
  }

  config.models.forEach(item => {
    if (!item.enabled) return
    const fieldErrors = {}
    if (item.provider === 'custom' && !isValidUrl(item.base_url)) {
      fieldErrors.base_url = '请输入有效的 http(s) Base URL'
    }
    if (!String(item.model || '').trim()) fieldErrors.model = '请输入模型 ID'
    const timeout = Number(item.timeout_seconds)
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 600) {
      fieldErrors.timeout_seconds = '请输入 1–600 的整数'
    }
    if (Object.keys(fieldErrors).length) {
      errors.models[item._uid] = fieldErrors
      valid = false
    }
  })

  const retries = Number(config.retry_count)
  if (!Number.isInteger(retries) || retries < 0 || retries > 5) {
    errors.retry_count = '请输入 0–5 的整数'
    valid = false
  }
  return valid
}

function save() {
  if (!validate()) return
  emit('save', {
    enabled: Boolean(config.enabled),
    mode: config.mode,
    language: config.language,
    trigger_scope: config.trigger_scope,
    scope_paths: String(config.scope_paths || '')
      .replace(/,/g, '\n')
      .split('\n')
      .map(line => line.trim().replace(/\\/g, '/').replace(/\/+$/, ''))
      .filter(Boolean),
    retry_count: safeRetry(config.retry_count),
    models: config.models.map(item => {
      const provider = providerOption(item.provider)
      return {
        name: String(item.name || '').trim(),
        enabled: Boolean(item.enabled),
        provider: provider.value,
        base_url: provider.value === 'custom'
          ? String(item.base_url || '').trim()
          : provider.baseUrl,
        api_key: String(item.api_key || '').trim(),
        model: String(item.model || '').trim(),
        web_search: Boolean(item.web_search) && provider.webSearch,
        timeout_seconds: safeTimeout(item.timeout_seconds),
      }
    }),
  })
}

async function testModel(index) {
  const model = config.models[index]
  if (!model) return
  const uid = model._uid
  const fieldErrors = {}
  if (model.provider === 'custom' && !isValidUrl(model.base_url)) {
    fieldErrors.base_url = '请输入有效的 http(s) Base URL'
  }
  if (!String(model.model || '').trim()) fieldErrors.model = '请输入模型 ID'
  const timeout = Number(model.timeout_seconds)
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > 600) {
    fieldErrors.timeout_seconds = '请输入 1–600 的整数'
  }
  if (Object.keys(fieldErrors).length) {
    errors.models[uid] = { ...(errors.models[uid] || {}), ...fieldErrors }
    testStates[uid] = { phase: 'failed', message: '请先补全模型配置' }
    resetTestStateLater(uid)
    return
  }

  const provider = providerOption(model.provider)
  clearTestTimer(uid)
  testStates[uid] = { phase: 'loading', message: '' }
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/test_model`, {
      name: model.name,
      provider: provider.value,
      base_url: provider.value === 'custom' ? model.base_url : provider.baseUrl,
      api_key: model.api_key,
      model: model.model,
      web_search: Boolean(model.web_search) && provider.webSearch,
      timeout_seconds: safeTimeout(model.timeout_seconds),
    })
    const result = pickTestResult(response)
    if (!result) {
      testStates[uid] = { phase: 'failed', message: '测试失败：接口未返回有效结果' }
      resetTestStateLater(uid)
      return
    }
    const success = result.success === true
    testStates[uid] = {
      phase: success ? 'success' : 'failed',
      message: String(result.message || (success ? '测试成功' : '测试失败')),
    }
    resetTestStateLater(uid)
  } catch (error) {
    console.error(error)
    testStates[uid] = { phase: 'failed', message: testErrorMessage(error) }
    resetTestStateLater(uid)
  }
}

onBeforeUnmount(() => {
  for (const uid of Array.from(testTimers.keys())) clearTestTimer(uid)
})
</script>

<template>
  <div class="ar-root">
    <style scoped>
      .ar-root :deep(.np-nowrap),
      .ar-root .np-nowrap { white-space: nowrap !important; }
      .ar-root :deep(.v-label),
      .ar-root :deep(.v-field__input),
      .ar-root :deep(.v-select__selection-text) { white-space: nowrap !important; }
      .ar-root :deep(.v-card-text) { padding: 10px 12px !important; }
      .ar-root :deep(.v-row + .v-row) { margin-top: 6px !important; }
      .ar-root :deep(.v-row > .v-col) { padding-top: 2px !important; padding-bottom: 2px !important; }
      .ar-root :deep(.v-switch .v-label) { font-size: 0.875rem !important; }
    </style>

    <div class="d-flex align-center ga-2 mb-3">
      <VIcon icon="mdi-brain" color="primary" size="20" />
      <span class="text-subtitle-1 font-weight-medium np-nowrap">AI 智能识别</span>
      <VSpacer />
      <VSwitch v-model="config.enabled" color="primary" label="启用插件" density="compact" hide-details="auto" />
    </div>

    <VCard variant="outlined" class="mb-3">
      <VCardText>
        <div class="d-flex align-center ga-2 mb-2">
          <VIcon icon="mdi-tune" color="primary" size="18" />
          <span class="text-subtitle-2 font-weight-medium np-nowrap">识别范围与模式</span>
        </div>
        <VRow density="compact" align="center">
          <VCol cols="12" md="5">
            <VSelect
              v-model="config.trigger_scope"
              :items="triggerOptions"
              item-title="title"
              item-value="value"
              label="触发范围"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="4">
            <VSelect
              v-model="config.mode"
              :items="modeOptions"
              item-title="title"
              item-value="value"
              label="识别模式"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="6" md="1">
            <VSelect
              v-model="config.language"
              :items="languageOptions"
              item-title="title"
              item-value="value"
              label="语言"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="6" md="2">
            <VTextField
              v-model.number="config.retry_count"
              type="number"
              min="0"
              max="5"
              step="1"
              label="每模型重试"
              density="compact"
              hide-details="auto"
              :error-messages="errors.retry_count"
              @update:model-value="errors.retry_count = ''"
            />
          </VCol>
          <VCol cols="12">
            <VTextarea
              v-model="config.scope_paths"
              label="媒体库 / 存储目录白名单（每行一个，留空则不限制）"
              placeholder="/share/CACHEDEV3_DATA/Movie&#10;/share/CACHEDEV3_DATA/Drama"
              rows="2"
              density="compact"
              hide-details="auto"
              persistent-placeholder
            />
          </VCol>
        </VRow>
        <div class="text-caption text-medium-emphasis np-nowrap mt-2">
          默认仅手动识别 / 手动整理触发；填写目录后可限定只处理媒体库内文件，订阅下载自动化不消耗模型。
        </div>
      </VCardText>
    </VCard>

    <div class="d-flex align-center ga-2 mb-2">
      <VIcon icon="mdi-format-list-numbered" color="primary" size="18" />
      <span class="text-subtitle-2 font-weight-medium np-nowrap">模型优先级</span>
      <span class="text-caption text-medium-emphasis np-nowrap">从上到下依次尝试</span>
      <VSpacer />
      <VBtn size="small" variant="tonal" color="primary" prepend-icon="mdi-plus" @click="addModel">
        新增模型
      </VBtn>
    </div>

    <VCard
      v-for="(model, index) in config.models"
      :key="model._uid"
      variant="outlined"
      class="mb-2"
      :class="{ 'opacity-60': !model.enabled }"
    >
      <VCardText>
        <div class="d-flex align-center ga-2 mb-2">
          <VChip size="small" color="primary" variant="tonal" label class="np-nowrap">#{{ index + 1 }}</VChip>
          <VSwitch
            :model-value="model.enabled"
            color="primary"
            label="启用"
            density="compact"
            hide-details="auto"
            :error-messages="modelErrors(model._uid).enabled"
            @update:model-value="value => onEnabledChange(model._uid, value)"
          />
          <VSwitch
            v-if="providerOption(model.provider).webSearch"
            v-model="model.web_search"
            color="secondary"
            label="联网搜索"
            density="compact"
            hide-details="auto"
            :disabled="!model.enabled"
            @update:model-value="onFieldChange(model._uid, 'web_search')"
          />
          <VSpacer />
          <VBtn icon="mdi-arrow-up" size="x-small" variant="text" :disabled="index === 0" title="上移" @click="moveModel(index, -1)" />
          <VBtn icon="mdi-arrow-down" size="x-small" variant="text" :disabled="index === config.models.length - 1" title="下移" @click="moveModel(index, 1)" />
          <VBtn icon="mdi-delete-outline" size="x-small" variant="text" color="error" :disabled="config.models.length <= 1" title="删除" @click="removeModel(index)" />
        </div>

        <VRow density="compact" align="center">
          <VCol cols="12" md="3">
            <VTextField
              v-model="model.name"
              label="备注名"
              placeholder="主模型"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="4">
            <VSelect
              :model-value="model.provider"
              :items="providerOptions"
              item-title="title"
              item-value="value"
              label="提供商"
              density="compact"
              hide-details="auto"
              :disabled="!model.enabled"
              @update:model-value="value => onProviderChange(model._uid, value)"
            />
          </VCol>
          <VCol cols="12" md="3">
            <VTextField
              v-model="model.model"
              label="模型 ID"
              placeholder="deepseek-flash"
              density="compact"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).model"
              @update:model-value="onFieldChange(model._uid, 'model')"
            />
          </VCol>
          <VCol cols="6" md="1">
            <VTextField
              v-model.number="model.timeout_seconds"
              type="number"
              min="1"
              max="600"
              step="1"
              label="超时(s)"
              density="compact"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).timeout_seconds"
              @update:model-value="onFieldChange(model._uid, 'timeout_seconds')"
            />
          </VCol>
          <VCol cols="6" md="1">
            <VBtn
              :color="testButtonColor(model._uid)"
              variant="tonal"
              size="small"
              :loading="testStateOf(model._uid).phase === 'loading'"
              :disabled="!model.enabled || testStateOf(model._uid).phase === 'loading'"
              :title="testStateOf(model._uid).message || '测试连接'"
              block
              @click="testModel(index)"
            >
              {{ testButtonText(model._uid) }}
            </VBtn>
          </VCol>
          <VCol cols="12" md="7">
            <VTextField
              v-model="model.api_key"
              type="password"
              autocomplete="new-password"
              label="API Key"
              density="compact"
              hide-details="auto"
              :disabled="!model.enabled"
              @update:model-value="onFieldChange(model._uid, 'api_key')"
            />
          </VCol>
          <VCol v-if="model.provider === 'custom'" cols="12" md="5">
            <VTextField
              v-model="model.base_url"
              label="自定义 Base URL"
              placeholder="https://api.example.com/v1"
              density="compact"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).base_url"
              @update:model-value="onFieldChange(model._uid, 'base_url')"
            />
          </VCol>
        </VRow>
      </VCardText>
    </VCard>

    <div class="d-flex justify-end ga-2 mt-4">
      <VBtn variant="text" size="small" @click="emit('close')">关闭</VBtn>
      <VBtn color="primary" variant="flat" size="small" prepend-icon="mdi-content-save" @click="save">保存</VBtn>
    </div>
  </div>
</template>
