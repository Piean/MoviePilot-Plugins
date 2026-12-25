<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import DirPickerDialog from './DirPickerDialog.vue'

const props = defineProps({
  initialConfig: { type: Object, default: () => ({}) },
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['save', 'close'])

const directionOptions = [
  { title: '115 → 本地（生成 STRM）', value: 'cloud_to_local' },
  { title: '本地 → 115（上传后本地变 STRM）', value: 'local_to_cloud' },
]
const languageOptions = [
  { title: '简体中文', value: 'zh' },
  { title: 'English', value: 'en' },
]
const urlFormatOptions = [
  { title: 'pickcode（默认，不带文件名）', value: 'pickcode' },
  { title: 'pickname（追加 file_name）', value: 'pickname' },
]
const DEFAULT_CLOUD_EXTENSIONS = 'mp4,mkv,ts,iso,rmvb,avi,mov,mpeg,mpg,wmv,3gp,asf,m4v,flv,m2ts,tp,f4v'
const DEFAULT_LOCAL_ATTACHMENT_EXTENSIONS = 'srt,ass,ssa,sub,idx,sup,vtt,mka,flac,ac3,dts,aac,opus,nfo,xml,jpg,jpeg,png,webp'
const FIXED_LOCAL_EXTENSION = 'strm'
const defaultCloudOptions = DEFAULT_CLOUD_EXTENSIONS.split(',')
const defaultLocalOptions = DEFAULT_LOCAL_ATTACHMENT_EXTENSIONS.split(',')

function parseExtensionList(value, fallback = '') {
  const source = Array.isArray(value) ? value : typeof value === 'string' ? value : fallback
  const parts = Array.isArray(source) ? source : String(source).replace(/\n/g, ',').split(',')
  const result = []
  for (const part of parts) {
    const ext = String(part || '').trim().toLowerCase().replace(/^\.+/, '')
    if (ext && !result.includes(ext)) result.push(ext)
  }
  return result
}

let sequence = 0
function nextId() {
  sequence += 1
  return `sync-${Date.now().toString(36)}-${sequence}`
}

function newInstance(overrides = {}) {
  return {
    id: nextId(),
    name: `同步实例 ${sequence}`,
    enabled: true,
    direction: 'cloud_to_local',
    source_path: '',
    target_path: '',
    mp_target: false,
    start_time: 0,
    ...overrides,
  }
}

function normalizeInstance(raw, index) {
  const value = raw && typeof raw === 'object' ? raw : {}
  const direction = value.direction === 'local_to_cloud' ? 'local_to_cloud' : 'cloud_to_local'
  return {
    id: typeof value.id === 'string' && value.id ? value.id : nextId(),
    name: typeof value.name === 'string' && value.name ? value.name : `同步实例 ${index + 1}`,
    enabled: value.enabled !== false,
    direction,
    source_path: typeof value.source_path === 'string' ? value.source_path : '',
    target_path: typeof value.target_path === 'string' ? value.target_path : '',
    mp_target: direction === 'cloud_to_local' && Boolean(value.mp_target),
    start_time: Number.isFinite(Number(value.start_time)) ? Math.max(0, Math.trunc(Number(value.start_time))) : 0,
  }
}

function normalizeConfig(raw) {
  const value = raw && typeof raw === 'object' ? raw : {}
  const hasInstanceList = Array.isArray(value.instances)
  const rawInstances = hasInstanceList ? value.instances : []
  return {
    enabled: Boolean(value.enabled),
    notify_enabled: Boolean(value.notify_enabled),
    notify_language: value.notify_language === 'en' ? 'en' : 'zh',
    storage_id: typeof value.storage_id === 'string' ? value.storage_id : '',
    scrape_enabled: Boolean(value.scrape_enabled),
    cloud_extensions: parseExtensionList(value.cloud_extensions, DEFAULT_CLOUD_EXTENSIONS),
    local_extensions: parseExtensionList(value.local_extensions, `${FIXED_LOCAL_EXTENSION},${DEFAULT_LOCAL_ATTACHMENT_EXTENSIONS}`)
      .filter(ext => ext !== FIXED_LOCAL_EXTENSION),
    blacklist: typeof value.blacklist === 'string' ? value.blacklist : '',
    min_file_size: Number.isFinite(Number(value.min_file_size)) ? Math.max(0, Math.trunc(Number(value.min_file_size))) : 0,
    url_format: value.url_format === 'pickname' ? 'pickname' : 'pickcode',
    url_encode: Boolean(value.url_encode),
    url_template_enabled: Boolean(value.url_template_enabled),
    url_template: typeof value.url_template === 'string' ? value.url_template : '',
    url_template_custom: typeof value.url_template_custom === 'string' ? value.url_template_custom : '',
    filename_template_enabled: Boolean(value.filename_template_enabled),
    filename_template: typeof value.filename_template === 'string' ? value.filename_template : '',
    filename_template_custom: typeof value.filename_template_custom === 'string' ? value.filename_template_custom : '',
    moviepilot_address: typeof value.moviepilot_address === 'string' ? value.moviepilot_address : '',
    instances: hasInstanceList ? rawInstances.map(normalizeInstance) : [newInstance()],
  }
}

const config = reactive(normalizeConfig(props.initialConfig))
const errors = reactive({})
const extensionError = ref('')
const storageItems = ref([])
const storageLoading = ref(false)
const storageError = ref('')
const diffStates = reactive({})
const dirPicker = reactive({
  visible: false,
  mode: 'local',
  initialPath: '',
  title: '',
  instanceId: '',
  field: '',
})

function pathModeFor(item, field) {
  if (field === 'source_path') return item.direction === 'cloud_to_local' ? 'cloud' : 'local'
  return item.direction === 'cloud_to_local' ? 'local' : 'cloud'
}

function openDirPicker(item, field) {
  const isSource = field === 'source_path'
  const mode = pathModeFor(item, field)
  let suffix = ''
  if (mode === 'local') suffix = isSource ? '本地来源文件夹' : '本地目标文件夹'
  else suffix = isSource ? '115 来源文件夹' : '115 目标文件夹'
  dirPicker.visible = true
  dirPicker.mode = mode
  dirPicker.initialPath = String(item[field] || '/') || '/'
  dirPicker.title = `选择${suffix}`
  dirPicker.instanceId = item.id
  dirPicker.field = field
}

function onDirSelected(path) {
  const item = config.instances.find(entry => entry.id === dirPicker.instanceId)
  if (item && dirPicker.field) {
    item[dirPicker.field] = path
    clearError(item.id)
  }
  dirPicker.visible = false
}

function unwrapResponse(response) {
  let current = response
  for (let i = 0; i < 4 && current && typeof current === 'object'; i += 1) {
    if (current.data && typeof current.data === 'object') {
      const nested = current.data
      if (Array.isArray(nested)) return nested
      if ('success' in nested || 'items' in nested || 'source_only' in nested) {
        current = nested
        continue
      }
    }
    break
  }
  return current
}

function errorMessage(error) {
  const data = error?.response?.data || error?.data || error
  if (data && typeof data === 'object') {
    const message = data?.data?.message || data.message || data.detail
    if (message) return String(message)
  }
  return error?.message ? String(error.message) : '请求失败'
}

async function loadStorages() {
  storageLoading.value = true
  storageError.value = ''
  try {
    const response = await props.api.get(`plugin/${props.pluginId}/storages`)
    const data = unwrapResponse(response)
    const items = Array.isArray(data?.items) ? data.items : []
    storageItems.value = items.map(item => ({
      title: `${item.name || item.id}（${item.type || '115'}）`,
      value: item.id,
    }))
    if (data?.message) storageError.value = String(data.message)
  } catch (error) {
    console.error(error)
    storageError.value = `读取 115 存储实例失败：${errorMessage(error)}`
  } finally {
    storageLoading.value = false
  }
}

onMounted(loadStorages)

function withTimeout(promise, milliseconds = 20000) {
  return Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(() => reject(new Error('目录对比超时，请查看 MP 日志')), milliseconds)),
  ])
}

function errorOf(id) {
  return errors[id] || ''
}

function clearError(id) {
  delete errors[id]
}

function tsToInput(timestamp) {
  const value = Number(timestamp || 0)
  if (!value) return ''
  const date = new Date(value * 1000)
  if (Number.isNaN(date.getTime())) return ''
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000)
  return local.toISOString().slice(0, 16)
}

function inputToTs(text) {
  if (!text) return 0
  const parsed = new Date(text).getTime()
  return Number.isFinite(parsed) ? Math.floor(parsed / 1000) : 0
}

function setStartTime(item, value) {
  item.start_time = inputToTs(value)
  clearError(item.id)
}

function onDirectionChange(item) {
  if (item.direction !== 'cloud_to_local') item.mp_target = false
  clearError(item.id)
}

function addInstance() {
  config.instances.push(newInstance())
}

function removeInstance(index) {
  const item = config.instances[index]
  if (item) {
    delete errors[item.id]
    delete diffStates[item.id]
  }
  config.instances.splice(index, 1)
}

function moveInstance(index, offset) {
  const target = index + offset
  if (target < 0 || target >= config.instances.length) return
  const [item] = config.instances.splice(index, 1)
  config.instances.splice(target, 0, item)
}

function validateConfig() {
  Object.keys(errors).forEach(key => delete errors[key])
  extensionError.value = ''
  let valid = true
  const cloudExtensions = parseExtensionList(config.cloud_extensions)
  const localExtensions = parseExtensionList(config.local_extensions).filter(ext => ext !== FIXED_LOCAL_EXTENSION)
  const localAll = [FIXED_LOCAL_EXTENSION, ...localExtensions]
  const overlap = cloudExtensions.filter(ext => localAll.includes(ext))
  if (!cloudExtensions.length) {
    extensionError.value = '“保留在 115 的文件类型”不能为空。'
    valid = false
  } else if (overlap.length) {
    extensionError.value = `同一个扩展名不能同时保留在 115 和本地：${overlap.join(', ')}。strm 固定保留在本地，不能再加入 115 列表。`
    valid = false
  }
  for (const item of config.instances) {
    if (!item.enabled) continue
    const messages = []
    if (!String(item.source_path || '').trim()) messages.push('请填写来源文件夹')
    if (!String(item.target_path || '').trim()) messages.push('请填写目标文件夹')
    if (item.direction === 'cloud_to_local') {
      if (item.source_path.trim() && !item.source_path.trim().startsWith('/')) messages.push('115 来源文件夹必须是 / 开头的绝对路径')
    } else if (item.target_path.trim() && !item.target_path.trim().startsWith('/')) {
      messages.push('115 目标文件夹必须是 / 开头的绝对路径')
    }
    if (messages.length) {
      errors[item.id] = messages.join('；')
      valid = false
    }
  }
  return valid
}

function save() {
  if (!validateConfig()) return
  const cloudExtensions = parseExtensionList(config.cloud_extensions)
  const localExtensions = parseExtensionList(config.local_extensions).filter(ext => ext !== FIXED_LOCAL_EXTENSION)
  emit('save', {
    enabled: Boolean(config.enabled),
    notify_enabled: Boolean(config.notify_enabled),
    notify_language: config.notify_language,
    storage_id: config.storage_id,
    scrape_enabled: Boolean(config.scrape_enabled),
    cloud_extensions: cloudExtensions.join(','),
    local_extensions: [FIXED_LOCAL_EXTENSION, ...localExtensions].join(','),
    blacklist: String(config.blacklist || ''),
    min_file_size: Number(config.min_file_size || 0),
    url_format: config.url_format,
    url_encode: Boolean(config.url_encode),
    url_template_enabled: Boolean(config.url_template_enabled),
    url_template: String(config.url_template || ''),
    url_template_custom: String(config.url_template_custom || ''),
    filename_template_enabled: Boolean(config.filename_template_enabled),
    filename_template: String(config.filename_template || ''),
    filename_template_custom: String(config.filename_template_custom || ''),
    moviepilot_address: String(config.moviepilot_address || '').trim(),
    instances: config.instances.map(item => ({
      id: item.id,
      name: String(item.name || '').trim() || '同步实例',
      enabled: Boolean(item.enabled),
      direction: item.direction,
      source_path: String(item.source_path || '').trim(),
      target_path: String(item.target_path || '').trim(),
      mp_target: item.direction === 'cloud_to_local' && Boolean(item.mp_target),
      start_time: Math.max(0, Math.trunc(Number(item.start_time || 0))),
    })),
  })
}

const canCompareReady = computed(() => !storageLoading.value)

async function compareDirectory(item) {
  const id = item.id
  diffStates[id] = {
    loading: true,
    error: '',
    source_only: [],
    target_only: [],
    done: false,
  }
  try {
    const response = await withTimeout(props.api.post(`plugin/${props.pluginId}/directory_diff`, { instance_id: id }))
    const data = unwrapResponse(response)
    if (!data || data.success === false) {
      diffStates[id] = {
        loading: false,
        error: String(data?.message || '目录对比失败'),
        source_only: [],
        target_only: [],
        done: false,
      }
    } else {
      diffStates[id] = {
        loading: false,
        error: '',
        source_only: Array.isArray(data.source_only) ? data.source_only : [],
        target_only: Array.isArray(data.target_only) ? data.target_only : [],
        done: true,
      }
    }
  } catch (error) {
    diffStates[id] = {
      loading: false,
      error: errorMessage(error),
      source_only: [],
      target_only: [],
      done: false,
    }
  }
}
</script>

<template>
  <div class="pa-4 p115-config">
    <div class="d-flex align-center flex-wrap ga-2 mb-3">
      <VIcon icon="mdi-folder-sync-outline" color="primary" size="26" />
      <div class="text-h6">115 STRM同步助手</div>
      <VChip size="x-small" variant="tonal" color="primary" label>v1.0.5</VChip>
      <span class="text-caption text-medium-emphasis">115 → 本地生成 STRM；本地 → 115 上传后变 STRM</span>
    </div>

    <VCard variant="tonal" class="mb-3">
      <VCardText>
        <div class="d-flex align-center flex-wrap ga-2 mb-2">
          <VIcon icon="mdi-cog-outline" size="18" color="primary" />
          <span class="text-subtitle-2 font-weight-medium">基础设置</span>
        </div>
        <VRow density="compact" align="center">
          <VCol cols="6" md="3">
            <VSwitch v-model="config.enabled" color="primary" label="启用插件" hide-details="auto" />
          </VCol>
          <VCol cols="6" md="3">
            <VSwitch v-model="config.notify_enabled" color="primary" label="通知开关" hide-details="auto" />
          </VCol>
          <VCol cols="12" md="3">
            <VSelect
              v-model="config.notify_language"
              :items="languageOptions"
              item-title="title"
              item-value="value"
              label="通知语言"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="3">
            <VSwitch :model-value="false" color="primary" label="115 签到（当前不可用）" disabled hide-details="auto" />
          </VCol>
        </VRow>
        <div class="text-caption text-medium-emphasis mt-1">
          绑定 MP 内置 u115（OAuth），无签到接口；如需签到请在 MP 存储里额外配置 115网盘Plus。
        </div>
      </VCardText>
    </VCard>

    <VCard variant="outlined" class="mb-3">
      <VCardText>
        <div class="d-flex align-center flex-wrap ga-2 mb-2">
          <VIcon icon="mdi-cloud-outline" size="18" color="primary" />
          <span class="text-subtitle-2 font-weight-medium">115 存储实例</span>
          <span class="text-caption text-medium-emphasis">来自 MP 设置 → 存储</span>
        </div>
        <VSelect
          v-model="config.storage_id"
          style="max-width: 760px"
          :items="storageItems"
          item-title="title"
          item-value="value"
          label="内置 u115 存储实例（不填则使用第一个）"
          density="compact"
          :loading="storageLoading"
          :menu-props="{ maxHeight: 320 }"
          hide-details="auto"
        />
        <VAlert v-if="storageError" type="warning" variant="tonal" density="compact" class="mt-2">
          {{ storageError }}
        </VAlert>
        <div class="text-caption text-medium-emphasis mt-2">
          本插件不读取/保存 115 Cookie，仅通过 MP 的 StorageChain 使用你已授权的存储实例。
        </div>
      </VCardText>
    </VCard>

    <VCard variant="outlined" class="mb-4">
      <VCardText>
        <div class="d-flex align-center flex-wrap ga-2 mb-2">
          <VIcon icon="mdi-tune-variant" color="primary" size="20" />
          <span class="text-subtitle-1 font-weight-medium">STRM 同步设置</span>
          <span class="text-caption text-medium-emphasis">全局，所有实例共用</span>
        </div>
        <VAlert type="info" variant="tonal" density="compact" class="mb-3">
          115 普通源自动扫描间隔按快照文件数自适应：5 / 10 / 15 / 30 分钟（<100 / <500 / <1000 / ≥1000 个文件）；MP 整理事件或本地监听触发时不等待间隔。
        </VAlert>

        <div class="text-subtitle-2 font-weight-medium mb-1">保留位置与扩展名</div>
        <div class="text-caption text-medium-emphasis mb-2">
          同一扩展名不能同时出现在两份列表中。.strm 固定保留在本地，不能再加入 115 列表。
        </div>
        <VRow density="compact">
          <VCol cols="12" md="6">
            <div class="text-body-2 font-weight-medium mb-1">保留在 115 的文件类型 <span class="text-caption text-medium-emphasis">默认媒体文件</span></div>
            <VCombobox
              v-model="config.cloud_extensions"
              :items="defaultCloudOptions"
              multiple
              chips
              closable-chips
              label="例如 mp4, mkv, iso"
              density="compact"
              hide-details="auto"
              :delimiters="[',', ' ']"
              @update:model-value="extensionError = ''"
            />
          </VCol>
          <VCol cols="12" md="6">
            <div class="d-flex align-center flex-wrap ga-2 mb-1">
              <span class="text-body-2 font-weight-medium">保留在本地存储的文件类型</span>
              <VChip size="x-small" color="primary" variant="tonal" label>.strm（固定）</VChip>
            </div>
            <VCombobox
              v-model="config.local_extensions"
              :items="defaultLocalOptions"
              multiple
              chips
              closable-chips
              label="字幕 / 音轨 / 刮削附件"
              density="compact"
              hide-details="auto"
              :delimiters="[',', ' ']"
              @update:model-value="extensionError = ''"
            />
          </VCol>
          <VCol v-if="extensionError" cols="12">
            <VAlert type="error" variant="tonal" density="compact">{{ extensionError }}</VAlert>
          </VCol>
          <VCol cols="12" md="4">
            <VSelect
              v-model="config.url_format"
              :items="urlFormatOptions"
              item-title="title"
              item-value="value"
              label="默认 STRM URL 格式"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="8">
            <div class="d-flex align-center flex-wrap ga-4" style="min-height: 40px">
              <VSwitch v-model="config.url_encode" color="primary" label="URL 编码" density="compact" hide-details="auto" />
              <VSwitch v-model="config.scrape_enabled" color="primary" label="自动刮削" density="compact" hide-details="auto" />
            </div>
          </VCol>
          <VCol cols="6" md="2">
            <VTextField
              v-model="config.min_file_size"
              style="max-width: 180px"
              type="number"
              label="最小媒体大小（字节）"
              density="compact"
              hide-details="auto"
            />
          </VCol>
          <VCol cols="12" md="10">
            <VTextField v-model="config.blacklist" label="文件名黑名单（换行分隔）" density="compact" hide-details="auto" />
          </VCol>
          <VCol cols="12">
            <VTextField
              v-model="config.moviepilot_address"
              label="MoviePilot 根地址（留空自动取 MP 设置）"
              placeholder="http://mp.example.com"
              density="compact"
              hide-details="auto"
            />
          </VCol>
        </VRow>

        <VExpansionPanels variant="accordion" flat density="compact" class="mt-2">
          <VExpansionPanel title="自定义 URL / 文件名模板">
            <VExpansionPanelText>
              <div class="text-caption text-medium-emphasis mb-2">
                URL 模板变量：base_url、pickcode、file_name、file_path、file_id；文件名模板变量：file_name、file_path、file_stem、file_suffix、file_id、ext。支持过滤器 upper、lower、urlencode、path_encode、sanitize。
              </div>
              <VRow density="compact">
                <VCol cols="12" md="6">
                  <VSwitch v-model="config.url_template_enabled" color="primary" label="启用 URL 模板" hide-details="auto" />
                </VCol>
                <VCol cols="12" md="6">
                  <VSwitch v-model="config.filename_template_enabled" color="primary" label="启用文件名模板" hide-details="auto" />
                </VCol>
                <VCol v-if="config.url_template_enabled" cols="12" md="6">
                  <VTextarea v-model="config.url_template" label="URL 基础模板（Jinja2 或 {{ 变量 | 过滤器 }}）" rows="2" auto-grow density="compact" hide-details="auto" />
                </VCol>
                <VCol v-if="config.url_template_enabled" cols="12" md="6">
                  <VTextarea v-model="config.url_template_custom" label="扩展名特定 URL 模板（ext1,ext2 => template）" rows="2" auto-grow density="compact" hide-details="auto" />
                </VCol>
                <VCol v-if="config.filename_template_enabled" cols="12" md="6">
                  <VTextarea v-model="config.filename_template" label="文件名基础模板" rows="2" auto-grow density="compact" hide-details="auto" />
                </VCol>
                <VCol v-if="config.filename_template_enabled" cols="12" md="6">
                  <VTextarea v-model="config.filename_template_custom" label="扩展名特定文件名模板（ext1,ext2 => template）" rows="2" auto-grow density="compact" hide-details="auto" />
                </VCol>
              </VRow>
            </VExpansionPanelText>
          </VExpansionPanel>
        </VExpansionPanels>
      </VCardText>
    </VCard>

    <div class="d-flex align-center mb-2">
      <div class="text-subtitle-1 font-weight-medium">同步实例</div>
      <VSpacer />
      <VBtn color="primary" variant="tonal" size="small" prepend-icon="mdi-plus" @click="addInstance">新增实例</VBtn>
    </div>

    <VAlert v-if="!config.instances.length" type="info" variant="tonal" class="mb-3">暂无同步实例，点击“新增实例”创建。</VAlert>

    <VCard v-for="(item, index) in config.instances" :key="item.id" variant="outlined" class="mb-3">
      <VCardText>
        <div class="d-flex align-center flex-wrap ga-2 mb-2">
          <VTextField
            v-model="item.name"
            label="实例名称"
            density="compact"
            hide-details="auto"
            style="max-width: 260px"
          />
          <VSwitch
            :model-value="item.enabled"
            color="primary"
            label="启用"
            density="compact"
            hide-details="auto"
            @update:model-value="value => { item.enabled = Boolean(value); clearError(item.id) }"
          />
          <VSpacer />
          <VBtn size="small" variant="text" :disabled="index === 0" @click="moveInstance(index, -1)">上移</VBtn>
          <VBtn size="small" variant="text" :disabled="index === config.instances.length - 1" @click="moveInstance(index, 1)">下移</VBtn>
          <VBtn size="small" variant="text" color="error" @click="removeInstance(index)">删除</VBtn>
        </div>

        <VRow density="compact">
          <VCol cols="12" md="6">
            <VSelect
              v-model="item.direction"
              :items="directionOptions"
              item-title="title"
              item-value="value"
              label="同步方向"
              density="compact"
              hide-details="auto"
              @update:model-value="onDirectionChange(item)"
            />
          </VCol>
          <VCol cols="12" md="6">
            <VTextField
              type="datetime-local"
              label="起始更新时间（留空=从最早/全量）"
              density="compact"
              hide-details="auto"
              :model-value="tsToInput(item.start_time)"
              @update:model-value="value => setStartTime(item, value)"
            />
          </VCol>
          <VCol cols="12" md="6">
            <VTextField
              :model-value="item.source_path"
              :label="item.direction === 'cloud_to_local' ? '115 来源文件夹' : '本地来源文件夹'"
              placeholder="点击选择文件夹"
              readonly
              density="compact"
              hide-details="auto"
              @click="openDirPicker(item, 'source_path')"
            >
              <template #append-inner>
                <VBtn
                  icon="mdi-folder-search-outline"
                  size="small"
                  variant="text"
                  title="选择文件夹"
                  @click.stop="openDirPicker(item, 'source_path')"
                />
              </template>
            </VTextField>
          </VCol>
          <VCol cols="12" md="6">
            <VTextField
              :model-value="item.target_path"
              :label="item.direction === 'cloud_to_local' ? '本地目标文件夹' : '115 目标文件夹'"
              placeholder="点击选择文件夹"
              readonly
              density="compact"
              hide-details="auto"
              @click="openDirPicker(item, 'target_path')"
            >
              <template #append-inner>
                <VBtn
                  icon="mdi-folder-search-outline"
                  size="small"
                  variant="text"
                  title="选择文件夹"
                  @click.stop="openDirPicker(item, 'target_path')"
                />
              </template>
            </VTextField>
          </VCol>
          <VCol v-if="item.direction === 'cloud_to_local'" cols="12">
            <VSwitch
              v-model="item.mp_target"
              color="primary"
              label="此 115 来源目录是 MP 整理目标目录（使用 MP TransferComplete 事件触发近实时同步）"
              hide-details="auto"
            />
            <div class="text-caption text-medium-emphasis">
              开启后：成功事件触发对应路径同步，并跳过 mp-transfer-* 临时目录；定时扫描保留 10 分钟宽限兜底。
            </div>
          </VCol>
        </VRow>

        <VAlert v-if="errorOf(item.id)" type="error" variant="tonal" density="compact" class="mt-2">
          {{ errorOf(item.id) }}
        </VAlert>

        <div class="d-flex align-center flex-wrap ga-2 mt-3">
          <VBtn
            size="small"
            variant="tonal"
            color="primary"
            prepend-icon="mdi-folder-compare"
            style="min-width: 112px; justify-content: center"
            :loading="diffStates[item.id]?.loading"
            :disabled="!canCompareReady"
            @click="compareDirectory(item)"
          >
            对比目录
          </VBtn>
          <span class="text-caption text-medium-emphasis">对比使用已保存的实例配置；只显示单边存在的下一级文件夹。</span>
        </div>

        <div v-if="diffStates[item.id]?.error" class="text-caption text-error mt-2">{{ diffStates[item.id].error }}</div>
        <div v-if="diffStates[item.id]?.done" class="mt-2">
          <div v-if="!diffStates[item.id].source_only.length && !diffStates[item.id].target_only.length" class="text-caption text-success">无差异</div>
          <VRow v-else density="compact">
            <VCol cols="12" md="6">
              <div class="text-caption text-medium-emphasis">仅来源有</div>
              <VChip v-for="name in diffStates[item.id].source_only" :key="name" size="small" class="ma-1" color="warning">{{ name }}</VChip>
              <span v-if="!diffStates[item.id].source_only.length" class="text-caption">—</span>
            </VCol>
            <VCol cols="12" md="6">
              <div class="text-caption text-medium-emphasis">仅目标有</div>
              <VChip v-for="name in diffStates[item.id].target_only" :key="name" size="small" class="ma-1" color="info">{{ name }}</VChip>
              <span v-if="!diffStates[item.id].target_only.length" class="text-caption">—</span>
            </VCol>
          </VRow>
        </div>
      </VCardText>
    </VCard>

    <DirPickerDialog
      v-model="dirPicker.visible"
      :api="api"
      :plugin-id="pluginId"
      :mode="dirPicker.mode"
      :initial-path="dirPicker.initialPath"
      :title="dirPicker.title"
      @select="onDirSelected"
    />

    <div class="d-flex justify-end ga-2 mt-5">
      <VBtn variant="text" @click="emit('close')">关闭</VBtn>
      <VBtn color="primary" variant="flat" prepend-icon="mdi-content-save" @click="save">保存</VBtn>
    </div>
  </div>
</template>

