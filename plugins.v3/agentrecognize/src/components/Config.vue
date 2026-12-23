<script setup>
import { reactive, ref } from 'vue'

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
]
const languageOptions = [
  { title: '中文', value: 'zh' },
  { title: 'English', value: 'en' },
]

let sequence = 0
const nextKey = () => `agentrecognize-model-${Date.now()}-${++sequence}`

function normalizeModel(item) {
  const value = item && typeof item === 'object' ? item : {}
  return {
    _uid: nextKey(),
    name: typeof value.name === 'string' ? value.name : '',
    enabled: value.enabled !== false,
    base_url: typeof value.base_url === 'string' ? value.base_url : '',
    api_key: typeof value.api_key === 'string' ? value.api_key : '',
    model: typeof value.model === 'string' ? value.model : '',
  }
}

function initialModels() {
  const raw = props.initialConfig?.models
  if (Array.isArray(raw) && raw.length) return raw.map(normalizeModel)
  return [normalizeModel({ enabled: true })]
}

function safeRetry(value) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return 0
  return Math.max(0, Math.min(5, Math.trunc(parsed)))
}

const config = reactive({
  enabled: Boolean(props.initialConfig?.enabled),
  mode: props.initialConfig?.mode === 'ai_first' ? 'ai_first' : 'mp_fallback',
  language: props.initialConfig?.language === 'en' ? 'en' : 'zh',
  retry_count: safeRetry(props.initialConfig?.retry_count),
  models: initialModels(),
})
const errors = ref([])

function isValidUrl(value) {
  try {
    const parsed = new URL(String(value || '').trim())
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.host)
  } catch {
    return false
  }
}

function addModel() {
  config.models.push(normalizeModel({ enabled: true }))
}

function removeModel(index) {
  config.models.splice(index, 1)
}

function moveModel(index, offset) {
  const target = index + offset
  if (target < 0 || target >= config.models.length) return
  const [item] = config.models.splice(index, 1)
  config.models.splice(target, 0, item)
}

function validate() {
  const issues = []
  const enabledModels = config.models.filter(item => item.enabled)
  if (!enabledModels.length) issues.push('至少启用一个模型。')
  config.models.forEach((item, index) => {
    if (!item.enabled) return
    if (!isValidUrl(item.base_url)) issues.push(`第 ${index + 1} 个已启用模型缺少合法的 http(s) Base URL。`)
    if (!String(item.model || '').trim()) issues.push(`第 ${index + 1} 个已启用模型缺少模型 ID。`)
  })
  const retries = Number(config.retry_count)
  if (!Number.isInteger(retries) || retries < 0 || retries > 5) {
    issues.push('重试次数必须是 0–5 的整数。')
  }
  return issues
}

function save() {
  errors.value = validate()
  if (errors.value.length) return
  emit('save', {
    enabled: Boolean(config.enabled),
    mode: config.mode,
    language: config.language,
    retry_count: safeRetry(config.retry_count),
    models: config.models.map(item => ({
      name: String(item.name || '').trim(),
      enabled: Boolean(item.enabled),
      base_url: String(item.base_url || '').trim(),
      api_key: String(item.api_key || '').trim(),
      model: String(item.model || '').trim(),
    })),
  })
}
</script>

<template>
  <div class="pa-5">
    <div class="text-h6 mb-2">AI 双源识别</div>
    <VAlert type="info" variant="tonal" class="mb-4">
      模型会一次返回豆瓣 mediainfo、TMDB mediainfo 和 same_media 判断。只有模型判定为同一影视后，才会按当前 MP 原生识别源的精确 ID 调用 MP 识别一次；MP 识别失败时交回 MP 自己的规则处理。模型按下方顺序启用，数组顺序即优先级。
    </VAlert>

    <VSwitch v-model="config.enabled" color="primary" label="启用插件" />
    <VRow class="mt-2">
      <VCol cols="12" md="6">
        <VSelect
          v-model="config.mode"
          :items="modeOptions"
          item-title="title"
          item-value="value"
          label="识别模式"
        />
      </VCol>
      <VCol cols="12" md="6">
        <VSelect
          v-model="config.language"
          :items="languageOptions"
          item-title="title"
          item-value="value"
          label="识别元数据语言（标题 / 简介）"
        />
      </VCol>
    </VRow>

    <VTextField
      v-model.number="config.retry_count"
      type="number"
      min="0"
      max="5"
      step="1"
      label="失败重试次数（所有启用模型共用）"
      hint="默认 0，不重试。每个启用模型最多尝试 1 + 重试次数 次；模型阶段失败才重试/切换模型。"
      persistent-hint
      class="mt-2"
    />

    <div class="d-flex align-center mt-6 mb-2">
      <div class="text-subtitle-1 font-weight-medium">模型列表（从上到下优先级递减）</div>
      <VSpacer />
      <VBtn color="primary" variant="tonal" prepend-icon="mdi-plus" @click="addModel">新增模型</VBtn>
    </div>

    <VAlert v-if="errors.length" type="error" variant="tonal" class="mb-3">
      <div v-for="(issue, index) in errors" :key="index">{{ issue }}</div>
    </VAlert>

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
            v-model="model.enabled"
            color="primary"
            label="启用此模型"
            density="compact"
            hide-details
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
            />
          </VCol>
          <VCol cols="12" md="5">
            <VTextField
              v-model="model.base_url"
              label="Base URL"
              placeholder="https://api.openai.com/v1"
              density="comfortable"
              :disabled="!model.enabled"
            />
          </VCol>
          <VCol cols="12" md="4">
            <VTextField
              v-model="model.model"
              label="模型 ID"
              placeholder="gpt-4.1-mini"
              density="comfortable"
              :disabled="!model.enabled"
            />
          </VCol>
          <VCol cols="12">
            <VTextField
              v-model="model.api_key"
              type="password"
              autocomplete="new-password"
              label="API Key"
              density="comfortable"
              :disabled="!model.enabled"
            />
          </VCol>
        </VRow>
      </VCardText>
    </VCard>

    <div class="d-flex justify-end ga-2 mt-5">
      <VBtn variant="text" @click="emit('close')">关闭</VBtn>
      <VBtn color="primary" variant="flat" prepend-icon="mdi-content-save" @click="save">保存</VBtn>
    </div>
  </div>
</template>
