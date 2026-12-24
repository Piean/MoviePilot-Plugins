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
  { title: 'AI 识别优先（失败回退 MP 原生）', value: 'ai_first' },
  { title: 'MP 失败后补充（MP 成功不调用模型）', value: 'mp_fallback' },
  { title: 'MP识别不符合时优化（仅标题语言不符时触发）', value: 'mp_title_mismatch' },
]
const languageOptions = [
  { title: '中文', value: 'zh' },
  { title: 'English', value: 'en' },
]
const providerOptions = [
  {
    title: 'DeepSeek（deepseek.com）',
    subtitle: 'https://api.deepseek.com/v1',
    value: 'deepseek',
    webSearch: true,
    baseUrl: 'https://api.deepseek.com/v1',
  },
  {
    title: '智谱 BigModel（bigmodel.cn）',
    subtitle: 'https://open.bigmodel.cn/api/paas/v4',
    value: 'zhipu',
    webSearch: true,
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
  },
  {
    title: 'OpenAI（api.openai.com）',
    subtitle: 'https://api.openai.com/v1',
    value: 'openai',
    webSearch: true,
    baseUrl: 'https://api.openai.com/v1',
  },
  {
    title: '阿里云百炼 / 通义千问（dashscope）',
    subtitle: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    value: 'dashscope',
    webSearch: true,
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  },
  {
    title: 'Kimi / Moonshot（moonshot.cn）',
    subtitle: 'https://api.moonshot.cn/v1',
    value: 'moonshot',
    webSearch: true,
    baseUrl: 'https://api.moonshot.cn/v1',
  },
  {
    title: '自定义（OpenAI 兼容）',
    subtitle: '自行填写 Base URL',
    value: 'custom',
    webSearch: false,
    baseUrl: '',
  },
]

let sequence = 0
const nextKey = () => `agentrecognize-model-${Date.now()}-${++sequence}`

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
    base_url: provider.value === 'custom'
      ? oldBaseUrl
      : (oldBaseUrl || provider.baseUrl),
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

const config = reactive({
  enabled: Boolean(props.initialConfig?.enabled),
  mode: props.initialConfig?.mode === 'ai_first'
    ? 'ai_first'
    : props.initialConfig?.mode === 'mp_title_mismatch'
      ? 'mp_title_mismatch'
      : 'mp_fallback',
  language: props.initialConfig?.language === 'en' ? 'en' : 'zh',
  only_file_meta: props.initialConfig?.only_file_meta !== false,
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
  onFieldChange(uid, 'provider')
  onFieldChange(uid, 'base_url')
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
  if (value) {
    clearEnabledErrors()
  } else if (errors.models[uid]) {
    delete errors.models[uid]
  }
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
    only_file_meta: Boolean(config.only_file_meta),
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
  <div class="pa-5">
    <div class="text-h6 mb-1">AI智能识别</div>
    <div class="text-body-2 text-medium-emphasis mb-4">
      按启用顺序依次尝试模型，匹配成功后交给 MoviePilot 处理。
    </div>

    <VSwitch v-model="config.enabled" color="primary" label="启用插件" />
    <VSwitch
      v-model="config.only_file_meta"
      color="primary"
      label="仅处理文件识别（跳过种子 / RSS / 订阅匹配）"
      density="compact"
      hide-details="auto"
    />
    <VRow class="mt-2">
      <VCol cols="12" md="6">
        <VSelect
          v-model="config.mode"
          :items="modeOptions"
          item-title="title"
          item-value="value"
          label="识别模式"
          density="comfortable"
          hide-details="auto"
        />
      </VCol>
      <VCol cols="6" md="3">
        <VSelect
          v-model="config.language"
          :items="languageOptions"
          item-title="title"
          item-value="value"
          label="识别语言"
          density="comfortable"
          hide-details="auto"
        />
      </VCol>
      <VCol cols="6" md="3">
        <VTextField
          v-model.number="config.retry_count"
          type="number"
          min="0"
          max="5"
          step="1"
          label="重试次数"
          density="comfortable"
          hide-details="auto"
          :error-messages="errors.retry_count"
          @update:model-value="errors.retry_count = ''"
        />
      </VCol>
    </VRow>

    <div class="text-subtitle-1 font-weight-medium mt-6 mb-2">
      模型列表（从上到下优先级递减）
    </div>

    <VCard
      v-for="(model, index) in config.models"
      :key="model._uid"
      variant="outlined"
      class="mb-3"
    >
      <VCardText>
        <div class="d-flex align-center flex-wrap ga-2 mb-2">
          <VChip color="primary" size="small">优先级 {{ index + 1 }}</VChip>
          <VSwitch
            :model-value="model.enabled"
            color="primary"
            label="启用此模型"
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
          <VBtn
            size="small"
            variant="text"
            :disabled="index === 0"
            @click="moveModel(index, -1)"
          >
            上移
          </VBtn>
          <VBtn
            size="small"
            variant="text"
            :disabled="index === config.models.length - 1"
            @click="moveModel(index, 1)"
          >
            下移
          </VBtn>
          <VBtn
            size="small"
            variant="text"
            color="error"
            :disabled="config.models.length <= 1"
            @click="removeModel(index)"
          >
            删除
          </VBtn>
        </div>

        <VRow density="comfortable">
          <VCol cols="12" md="3">
            <VTextField
              v-model="model.name"
              label="备注名"
              placeholder="主模型 / 备用模型"
              density="comfortable"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="5">
            <VSelect
              :model-value="model.provider"
              :items="providerOptions"
              item-title="title"
              item-value="value"
              label="模型提供商 / Base URL"
              density="comfortable"
              hide-details="auto"
              :disabled="!model.enabled"
              @update:model-value="value => onProviderChange(model._uid, value)"
            />
          </VCol>
          <VCol cols="12" md="4">
            <VTextField
              v-model="model.model"
              label="模型 ID"
              placeholder="deepseek-flash / glm-4.5"
              density="comfortable"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).model"
              @update:model-value="onFieldChange(model._uid, 'model')"
            />
          </VCol>
          <VCol cols="12" md="8">
            <VTextField
              v-model="model.api_key"
              type="password"
              autocomplete="new-password"
              label="API Key"
              density="comfortable"
              hide-details="auto"
              :disabled="!model.enabled"
              @update:model-value="onFieldChange(model._uid, 'api_key')"
            />
          </VCol>
          <VCol cols="6" md="2">
            <VTextField
              v-model.number="model.timeout_seconds"
              type="number"
              min="1"
              max="600"
              step="1"
              label="超时（秒）"
              density="comfortable"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).timeout_seconds"
              @update:model-value="onFieldChange(model._uid, 'timeout_seconds')"
            />
          </VCol>
          <VCol cols="6" md="2" class="d-flex align-center">
            <VBtn
              :color="testButtonColor(model._uid)"
              variant="tonal"
              :loading="testStateOf(model._uid).phase === 'loading'"
              :disabled="!model.enabled || testStateOf(model._uid).phase === 'loading'"
              :title="testStateOf(model._uid).message || '测试模型配置'"
              block
              @click="testModel(index)"
            >
              {{ testButtonText(model._uid) }}
            </VBtn>
          </VCol>
          <VCol v-if="model.provider === 'custom'" cols="12">
            <VTextField
              v-model="model.base_url"
              label="自定义 Base URL"
              placeholder="https://api.example.com/v1"
              density="comfortable"
              hide-details="auto"
              :disabled="!model.enabled"
              :error-messages="modelErrors(model._uid).base_url"
              @update:model-value="onFieldChange(model._uid, 'base_url')"
            />
          </VCol>
        </VRow>
      </VCardText>
    </VCard>

    <VBtn color="primary" variant="tonal" prepend-icon="mdi-plus" block @click="addModel">
      新增模型
    </VBtn>

    <div class="d-flex justify-end ga-2 mt-5">
      <VBtn variant="text" @click="emit('close')">关闭</VBtn>
      <VBtn color="primary" variant="flat" prepend-icon="mdi-content-save" @click="save">保存</VBtn>
    </div>
  </div>
</template>
