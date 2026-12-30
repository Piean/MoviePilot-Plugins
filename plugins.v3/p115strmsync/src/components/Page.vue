<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

const props = defineProps({
  api: { type: Object, default: () => ({}) },
  pluginId: { type: String, default: '' },
  sourcePluginId: { type: String, default: '' },
})
const emit = defineEmits(['layout'])

// MP 3.x 宿主通过 layout 事件读取插件数据弹窗宽度；默认 80rem 会在 1040px 内容外留大片空白。
emit('layout', { maxWidth: '65rem' })

const loading = ref(false)
const error = ref('')
const overview = ref(null)
const selectedId = ref('')
const snackbar = reactive({ show: false, message: '', color: 'primary' })
const diffDialog = reactive({ visible: false, loading: false, error: '', item: null, source_only: [], target_only: [] })

function unwrap(response) {
  let current = response
  for (let i = 0; i < 4 && current && typeof current === 'object'; i += 1) {
    if (current.data && typeof current.data === 'object' && !Array.isArray(current.data)) {
      const nested = current.data
      if ('instances' in nested || 'runs' in nested || 'source_only' in nested || 'success' in nested) {
        current = nested
        continue
      }
    }
    break
  }
  return current
}

function withTimeout(promise, milliseconds = 20000) {
  return Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(() => reject(new Error('目录对比超时，请查看 MP 日志')), milliseconds)),
  ])
}

function errorMessage(err) {
  const data = err?.response?.data || err?.data || err
  if (data && typeof data === 'object') {
    const message = data?.data?.message || data.message || data.detail
    if (message) return String(message)
  }
  return err?.message ? String(err.message) : '请求失败'
}

function toast(message, color = 'primary') {
  snackbar.message = message
  snackbar.color = color
  snackbar.show = true
}

// 时间一律按 MoviePilot 程序所在时区显示（后端返回 timezone_offset_seconds），
// 不跟随浏览器/系统时区，避免浏览器时区与 MP 不同时出现 8 小时偏差。
const serverOffsetSeconds = computed(() => {
  const value = Number(overview.value?.timezone_offset_seconds)
  return Number.isFinite(value) && overview.value?.timezone_offset_seconds !== undefined
    ? value
    : -new Date().getTimezoneOffset() * 60
})

function pad2(value) {
  return String(value).padStart(2, '0')
}

function formatServerEpoch(epochMs) {
  const shifted = new Date(Number(epochMs) + serverOffsetSeconds.value * 1000)
  if (Number.isNaN(shifted.getTime())) return ''
  return `${shifted.getUTCFullYear()}/${pad2(shifted.getUTCMonth() + 1)}/${pad2(shifted.getUTCDate())} ${pad2(shifted.getUTCHours())}:${pad2(shifted.getUTCMinutes())}`
}

function formatServerEpochWithSeconds(epochMs) {
  const shifted = new Date(Number(epochMs) + serverOffsetSeconds.value * 1000)
  if (Number.isNaN(shifted.getTime())) return ''
  return `${formatServerEpoch(epochMs)}:${pad2(shifted.getUTCSeconds())}`
}

function formatTime(value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? String(value) : formatServerEpochWithSeconds(date.getTime())
}

function formatTimestamp(seconds) {
  if (!seconds) return '—'
  const date = new Date(Number(seconds) * 1000)
  return Number.isNaN(date.getTime()) ? String(seconds) : formatServerEpochWithSeconds(date.getTime())
}

function formatMinuteTimestamp(seconds) {
  if (!seconds) return '—'
  const date = new Date(Number(seconds) * 1000)
  if (Number.isNaN(date.getTime())) return String(seconds)
  return formatServerEpoch(date.getTime())
}

function formatDuration(ms) {
  const value = Math.max(0, Math.round(Number(ms || 0)))
  const minutes = Math.floor(value / 60000)
  const seconds = Math.floor((value % 60000) / 1000)
  const millis = value % 1000
  if (!minutes && !seconds) return `${millis} 毫秒`
  const parts = []
  if (minutes) parts.push(`${minutes} 分`)
  if (seconds) parts.push(`${seconds} 秒`)
  if (millis) parts.push(`${millis} 毫秒`)
  return parts.join(' ') || '0 毫秒'
}

function formatBytes(value) {
  const n = Number(value || 0)
  if (!Number.isFinite(n) || n <= 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let v = n
  let i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1 }
  return `${v >= 100 ? v.toFixed(0) : v.toFixed(2)} ${units[i]}`
}

function directionLabel(value) {
  return value === 'local_to_cloud' ? '本地 → 115' : '115 → 本地'
}

function triggerLabel(value) {
  if (value === 'scheduled') return '定时'
  if (value === 'manual') return '手动'
  if (value === 'mp_event') return 'MP整理事件'
  if (value === 'watch') return '本地监听'
  return value || '—'
}

const instances = computed(() => overview.value?.instances || [])

function enabledCount() {
  return instances.value.filter(item => item.enabled).length
}

function nextScheduledTime() {
  const candidates = instances.value
    .filter(item => item.enabled && item.direction === 'cloud_to_local' && item.next_run_at)
    .map(item => Number(item.next_run_at))
    .filter(value => Number.isFinite(value))
    .sort((a, b) => a - b)
  return candidates.length ? candidates[0] : null
}

const selectedInstance = computed(() => instances.value.find(item => item.id === selectedId.value) || null)

const selectedRuns = computed(() => {
  const runs = overview.value?.runs || []
  if (!selectedId.value) return runs
  return runs.filter(run => run.instance_id === selectedId.value)
})

const account = computed(() => overview.value?.account || null)
const selectedStats = computed(() => selectedInstance.value?.stats_24h || {})

const accountSpace = computed(() => account.value?.space || {})

const accountPercent = computed(() => {
  const space = accountSpace.value
  const total = Number(space.total || 0)
  const used = Number(space.used || 0)
  if (!total || !used) return 0
  return Math.min(100, Math.max(0, Math.round((used / total) * 100)))
})

function vipLabel() {
  const vip = account.value?.vip || {}
  const name = vip.level_name || '普通用户'
  if (vip.expire_text) return `${name} · 到期 ${vip.expire_text}`
  return name
}

function lastRunOf(item) {
  return item?.last_run || null
}

function runErrorText(run) {
  return String(run?.error || run?.failures?.[0]?.error || '')
}


const errorMenuKey = ref('')
let errorCloseTimer = null

function errorKey(run, index) {
  return `${run?.started_at || ''}-${index}`
}

function clearErrorCloseTimer() {
  if (errorCloseTimer) {
    clearTimeout(errorCloseTimer)
    errorCloseTimer = null
  }
}

function openErrorMenu(key) {
  clearErrorCloseTimer()
  errorMenuKey.value = key
}

function scheduleErrorClose() {
  clearErrorCloseTimer()
  errorCloseTimer = setTimeout(() => {
    errorMenuKey.value = ''
    errorCloseTimer = null
  }, 300)
}

function setErrorMenu(key, value) {
  if (value) openErrorMenu(key)
  else if (errorMenuKey.value === key) {
    clearErrorCloseTimer()
    errorMenuKey.value = ''
  }
}

onBeforeUnmount(clearErrorCloseTimer)

async function copyError(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const input = document.createElement('textarea')
      input.value = text
      input.style.position = 'fixed'
      input.style.opacity = '0'
      document.body.appendChild(input)
      input.select()
      document.execCommand('copy')
      document.body.removeChild(input)
    }
    toast('错误信息已复制')
  } catch (err) {
    toast('复制失败，请手动选择复制', 'error')
  }
}

function runSummary(run) {
  if (!run) return '尚未运行'
  if (run.error) return run.error
  if (run.direction === 'local_to_cloud') {
    return `上传 ${run.uploaded || 0} · STRM ${run.media_written || 0} · 失败 ${run.failed || 0}`
  }
  return `新增 ${run.new_files || 0} · 同步 ${run.media_written || 0} · 失败 ${run.failed || 0}`
}

function syncCount(stats, direction) {
  return direction === 'local_to_cloud' ? (stats.uploaded || 0) : (stats.media_written || 0)
}

const selectedStatItems = computed(() => {
  const item = selectedInstance.value
  if (!item) return []
  const stats = selectedStats.value || {}
  if (item.direction === 'local_to_cloud') {
    return [
      { label: '上传', value: stats.uploaded || 0 },
      { label: 'STRM', value: stats.media_written || 0 },
      { label: '跳过', value: stats.skipped || 0 },
      { label: '失败', value: stats.failed || 0 },
    ]
  }
  return [
    { label: '快照', value: item.snapshot_count != null ? item.snapshot_count : '—' },
    { label: '新增', value: stats.new_files || 0 },
    { label: '同步', value: syncCount(stats, item.direction) },
    { label: '跳过', value: stats.skipped || 0 },
    { label: '失败', value: stats.failed || 0 },
  ]
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const response = await props.api.get(`plugin/${props.pluginId}/overview`)
    const data = unwrap(response)
    overview.value = data && typeof data === 'object' && 'instances' in data ? data : null
    const list = overview.value?.instances || []
    if (!selectedId.value || !list.some(item => item.id === selectedId.value)) {
      selectedId.value = list.length ? list[0].id : ''
    }
  } catch (err) {
    console.error(err)
    error.value = `读取同步状态失败：${errorMessage(err)}`
  } finally {
    loading.value = false
  }
}

onMounted(load)

async function runInstance(item) {
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/run`, { instance_id: item.id })
    const data = unwrap(response)
    if (data?.success === false) {
      toast(String(data.message || '提交同步失败'), 'error')
      return
    }
    toast(`已提交同步：${item.name}`)
    setTimeout(load, 1500)
  } catch (err) {
    toast(errorMessage(err), 'error')
  }
}

async function runAll() {
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/run`, {})
    const data = unwrap(response)
    if (data?.success === false) {
      toast(String(data.message || '提交同步失败'), 'error')
      return
    }
    toast('已提交全部启用实例同步')
    setTimeout(load, 1500)
  } catch (err) {
    toast(errorMessage(err), 'error')
  }
}

async function clearSnapshot(item) {
  try {
    const response = await props.api.post(`plugin/${props.pluginId}/clear_snapshot`, { instance_id: item.id })
    const data = unwrap(response)
    if (data?.success === false) {
      toast(String(data.message || '清除快照失败'), 'error')
      return
    }
    toast(`已清除 ${item.name} 的快照，下次同步会完整扫描重建基线`)
    await load()
  } catch (err) {
    toast(errorMessage(err), 'error')
  }
}

async function showDiff(item) {
  diffDialog.visible = true
  diffDialog.loading = true
  diffDialog.error = ''
  diffDialog.item = item
  diffDialog.source_only = []
  diffDialog.target_only = []
  try {
    const response = await withTimeout(props.api.post(`plugin/${props.pluginId}/directory_diff`, { instance_id: item.id }))
    const data = unwrap(response)
    if (!data || data.success === false) {
      diffDialog.error = String(data?.message || '目录对比失败')
    } else {
      diffDialog.source_only = Array.isArray(data.source_only) ? data.source_only : []
      diffDialog.target_only = Array.isArray(data.target_only) ? data.target_only : []
    }
  } catch (err) {
    diffDialog.error = errorMessage(err)
  } finally {
    diffDialog.loading = false
  }
}
</script>

<template>
  <div class="pa-5" style="max-width: 1040px; margin: 0 auto">
    <div class="d-flex align-center ga-3 mb-4">
      <div>
        <div class="text-h6">115 STRM 同步助手</div>
        <div class="text-caption text-medium-emphasis mt-1">115 源生成 STRM；本地源上传后变 STRM。仅同步 115，不含媒体服务器。</div>
      </div>
      <VSpacer />
      <VBtn color="primary" variant="tonal" prepend-icon="mdi-play" :disabled="!overview?.enabled" @click="runAll">同步全部</VBtn>
      <VBtn variant="tonal" prepend-icon="mdi-refresh" :loading="loading" @click="load">刷新</VBtn>
    </div>

    <VAlert v-if="error" type="error" variant="tonal" class="mb-4">{{ error }}</VAlert>

    <VAlert v-if="overview?.validation_messages?.length" type="warning" variant="tonal" class="mb-4">
      <div class="font-weight-medium mb-1">配置问题</div>
      <div v-for="(message, index) in overview.validation_messages" :key="index">• {{ message }}</div>
    </VAlert>

    <VAlert v-if="overview?.storage?.message" type="warning" variant="tonal" class="mb-4">
      {{ overview.storage.message }}
    </VAlert>

    <VRow class="mb-4">
      <VCol cols="12" md="6">
        <VCard variant="tonal" class="pa-4 h-100">
          <div class="d-flex align-center ga-2">
            <VIcon icon="mdi-tune-variant" color="primary" size="20" />
            <span class="text-subtitle-2 font-weight-medium">插件状态</span>
            <VChip size="small" :color="overview?.enabled ? 'success' : 'grey'" class="ms-1">{{ overview?.enabled ? '已启用' : '未启用' }}</VChip>
          </div>
          <div class="d-flex align-center justify-space-between flex-wrap ga-2 text-body-2 mt-3">
            <span>运行实例：{{ enabledCount() }} 启用 / {{ instances.length }} 个</span>
            <span>MP整理监听：{{ overview?.mp_transfer_listen ? '已开启' : '未开启' }}</span>
          </div>
          <div class="d-flex align-center justify-space-between flex-wrap ga-2 text-body-2 mt-1">
            <span>运行方式：自适应 5/10/15/30 分钟</span>
            <span>下次自动扫描：{{ nextScheduledTime() ? formatMinuteTimestamp(nextScheduledTime()) : '—' }}</span>
          </div>
        </VCard>
      </VCol>
      <VCol cols="12" md="6">
        <VCard variant="tonal" class="pa-4 h-100">
          <div class="d-flex align-center flex-wrap ga-2 mb-2">
            <VIcon icon="mdi-account-circle-outline" color="primary" size="20" />
            <span class="text-subtitle-2 font-weight-medium">115 账号</span>
            <VChip v-if="account?.available" size="x-small" :color="account?.vip?.level_name ? 'warning' : 'grey'" variant="tonal">{{ vipLabel() }}</VChip>
            <VSpacer />
            <VChip size="x-small" variant="tonal" color="info">签到：{{ account?.checkin?.label || '内置 u115 不支持签到' }}</VChip>
          </div>
          <template v-if="account?.available">
            <div class="d-flex align-center ga-2">
              <span class="text-body-2 font-weight-medium">{{ account.user_name || '—' }}</span>
              <span v-if="account.user_id" class="text-caption text-medium-emphasis">UID {{ account.user_id }}</span>
            </div>
            <div class="text-caption text-medium-emphasis mt-1">
              已用 {{ accountSpace.used_text || formatBytes(accountSpace.used) }} / {{ accountSpace.total_text || formatBytes(accountSpace.total) }} · 剩余 {{ accountSpace.remain_text || formatBytes(accountSpace.remain) }} · {{ accountPercent }}%
            </div>
            <VProgressLinear :model-value="accountPercent" color="primary" height="6" rounded class="mt-1" />
          </template>
          <div v-else class="text-body-2 text-medium-emphasis">{{ account?.message || '未连接 115 存储' }}</div>
        </VCard>
      </VCol>
    </VRow>

    <VCard variant="outlined" class="mx-n3 mb-4">
      <VCardText>
        <div class="d-flex align-center mb-2">
          <VIcon icon="mdi-swap-horizontal" color="primary" size="20" class="me-2" />
          <span class="text-subtitle-1 font-weight-medium">同步实例</span>
          <span class="text-caption text-medium-emphasis ms-2">点击实例切换查看</span>
        </div>

        <div v-if="!instances.length" class="text-body-2 text-medium-emphasis">暂无同步实例，请先到配置页添加。</div>
        <template v-else>
          <VTabs v-model="selectedId" color="primary" density="comfortable" show-arrows>
            <VTab v-for="item in instances" :key="item.id" :value="item.id">
              <span class="d-inline-flex align-center ga-2">
                <span
                  class="rounded-circle d-inline-block flex-shrink-0"
                  :style="{ width: '8px', height: '8px', background: item.enabled ? 'rgb(var(--v-theme-success))' : 'rgba(128,128,128,.55)' }"
                />
                <span :class="item.enabled ? 'text-success' : 'text-medium-emphasis'">{{ item.name }}</span>
              </span>
            </VTab>
          </VTabs>

          <VCard v-if="selectedInstance" variant="tonal" class="mt-3">
            <VCardText>
              <div class="d-flex align-center flex-wrap ga-2 mb-2">
                <VChip size="small" :color="selectedInstance.enabled ? 'success' : 'grey'">{{ selectedInstance.enabled ? '启用' : '禁用' }}</VChip>
                <VChip size="small" variant="tonal">{{ directionLabel(selectedInstance.direction) }}</VChip>
                <template v-if="lastRunOf(selectedInstance)">
                  <VChip size="small" :color="lastRunOf(selectedInstance).success ? 'success' : 'error'" variant="tonal">
                    最近运行{{ lastRunOf(selectedInstance).success ? '成功' : '失败' }} · {{ formatTime(lastRunOf(selectedInstance).finished_at) }}
                  </VChip>
                  <span class="text-caption text-medium-emphasis">{{ runSummary(lastRunOf(selectedInstance)) }}</span>
                </template>
                <VChip v-else size="small" variant="tonal">尚未运行</VChip>
                <VSpacer />
                <VBtn size="small" color="primary" variant="tonal" :disabled="!selectedInstance.enabled" @click="runInstance(selectedInstance)">立即同步</VBtn>
                <VBtn size="small" variant="tonal" @click="showDiff(selectedInstance)">目录对比</VBtn>
                <VBtn v-if="selectedInstance.direction === 'cloud_to_local'" size="small" variant="tonal" @click="clearSnapshot(selectedInstance)">清除快照</VBtn>
              </div>
              <VRow dense>
                <VCol cols="12" md="2">
                  <div class="text-caption text-medium-emphasis">来源</div>
                  <div class="text-body-2 text-break">{{ selectedInstance.source_path || '—' }}</div>
                </VCol>
                <VCol cols="12" md="3">
                  <div class="text-caption text-medium-emphasis">目标</div>
                  <div class="text-body-2 text-break">{{ selectedInstance.target_path || '—' }}</div>
                </VCol>
                <VCol cols="12" md="2">
                  <template v-if="selectedInstance.direction === 'cloud_to_local'">
                    <div class="text-caption text-medium-emphasis">下次自动扫描</div>
                    <div class="text-body-2 text-no-wrap">{{ selectedInstance.next_run_at ? formatTimestamp(selectedInstance.next_run_at) : '—' }}</div>
                  </template>
                  <template v-else>
                    <div class="text-caption text-medium-emphasis">触发方式</div>
                    <div class="text-body-2">本地实时监听</div>
                  </template>
                </VCol>
                <VCol cols="12" md="5" class="text-right">
                  <div class="text-caption text-medium-emphasis">24H 同步统计</div>
                  <div class="text-body-2 d-flex flex-nowrap justify-end text-no-wrap" style="gap: 8px; white-space: nowrap">
                    <span v-for="stat in selectedStatItems" :key="stat.label" class="text-no-wrap">{{ stat.label }} {{ stat.value }}</span>
                  </div>
                </VCol>
              </VRow>
            </VCardText>
          </VCard>
        </template>
      </VCardText>
    </VCard>

    <VCard variant="outlined" class="mx-n3">
      <VCardText>
        <div class="d-flex align-center mb-4">
          <VIcon icon="mdi-history" color="primary" size="20" class="me-2" />
          <span class="text-subtitle-1 font-weight-medium">最近运行</span>
        </div>
        <div style="overflow-x: auto">
          <VTable density="comfortable" class="text-body-2">
            <thead>
              <tr>
                <th class="text-no-wrap">完成时间</th>
                <th class="text-no-wrap">触发</th>
                <th>结果</th>
                <template v-if="selectedInstance?.direction === 'local_to_cloud'">
                  <th>扫描</th>
                  <th>新增</th>
                  <th>STRM</th>
                  <th>上传</th>
                  <th>跳过</th>
                  <th>失败</th>
                </template>
                <template v-else>
                  <th>扫描</th>
                  <th>新增</th>
                  <th>STRM</th>
                  <th>下载</th>
                  <th>跳过</th>
                  <th>失败</th>
                </template>
                <th class="text-no-wrap">耗时</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!selectedRuns.length">
                <td colspan="10" class="text-center text-medium-emphasis py-6">{{ loading ? '读取中…' : '暂无运行记录' }}</td>
              </tr>
              <tr v-for="(run, index) in selectedRuns" :key="`${run.started_at}-${index}`">
                <td class="text-no-wrap">{{ formatTime(run.finished_at) }}</td>
                <td class="text-no-wrap">{{ triggerLabel(run.trigger) }}</td>
                <td class="text-no-wrap">
                  <div class="d-flex align-center ga-2 text-no-wrap">
                    <VChip size="small" :color="run.success ? 'success' : 'error'">{{ run.success ? '成功' : '失败' }}</VChip>
                    <VMenu
                      v-if="runErrorText(run)"
                      location="top"
                      :max-width="560"
                      :close-on-content-click="false"
                      :open-on-click="false"
                      :model-value="errorMenuKey === errorKey(run, index)"
                      @update:model-value="value => setErrorMenu(errorKey(run, index), value)"
                    >
                      <template #activator="{ props: menuProps }">
                        <button
                          v-bind="menuProps"
                          type="button"
                          class="text-caption text-error text-truncate"
                          style="max-width: 260px; min-width: 0; padding: 0; border: 0; background: transparent; font: inherit; text-align: left; vertical-align: middle; cursor: pointer"
                          title="悬停查看完整错误"
                          @mouseenter="openErrorMenu(errorKey(run, index))"
                          @mouseleave="scheduleErrorClose"
                          @focus="openErrorMenu(errorKey(run, index))"
                          @blur="scheduleErrorClose"
                        >{{ runErrorText(run).replace(/\s+/g, ' ').trim() }}</button>
                      </template>
                      <div
                        class="pa-3 d-flex align-start ga-2"
                        style="background-color: rgb(var(--v-theme-surface)); color: rgb(var(--v-theme-on-surface)); border: 1px solid rgba(var(--v-theme-on-surface), 0.16); border-radius: 8px; max-width: min(560px, calc(100vw - 24px)); box-shadow: 0 4px 18px rgba(0, 0, 0, 0.45); opacity: 1"
                        @mouseenter="openErrorMenu(errorKey(run, index))"
                        @mouseleave="scheduleErrorClose"
                        @focusin="openErrorMenu(errorKey(run, index))"
                        @focusout="scheduleErrorClose"
                      >
                        <pre class="text-caption ma-0 flex-grow-1" style="min-width: 0; max-width: min(470px, calc(100vw - 110px)); max-height: min(50vh, 420px); overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font-family: inherit">{{ runErrorText(run) }}</pre>
                        <VBtn
                          class="flex-shrink-0"
                          icon="mdi-content-copy"
                          size="x-small"
                          variant="text"
                          title="复制错误信息"
                          @click.stop="copyError(runErrorText(run))"
                        />
                      </div>
                    </VMenu>
                  </div>
                </td>
                <template v-if="selectedInstance?.direction === 'local_to_cloud'">
                  <td>{{ run.scanned || 0 }}</td>
                  <td>{{ run.new_files || 0 }}</td>
                  <td>{{ run.media_written || 0 }}</td>
                  <td>{{ run.uploaded || 0 }}</td>
                  <td>{{ run.skipped || 0 }}</td>
                  <td>{{ run.failed || 0 }}</td>
                </template>
                <template v-else>
                  <td>{{ run.scanned || 0 }}</td>
                  <td>{{ run.new_files || 0 }}</td>
                  <td>{{ run.media_written || 0 }}</td>
                  <td>{{ run.sidecar_written || 0 }}</td>
                  <td>{{ run.skipped || 0 }}</td>
                  <td>{{ run.failed || 0 }}</td>
                </template>
                <td class="text-no-wrap">{{ formatDuration(run.duration_ms) }}</td>
              </tr>
            </tbody>
          </VTable>
        </div>
      </VCardText>
    </VCard>

    <VDialog v-model="diffDialog.visible" max-width="620">
      <VCard>
        <VCardTitle class="text-subtitle-1">目录对比 · {{ diffDialog.item?.name }}</VCardTitle>
        <VCardText>
          <div class="text-caption text-medium-emphasis mb-3">只显示两边不一致的下一级文件夹；仅在手动对比时读取目录。</div>
          <div v-if="diffDialog.loading" class="text-medium-emphasis py-4">正在对比…</div>
          <VAlert v-else-if="diffDialog.error" type="error" variant="tonal">{{ diffDialog.error }}</VAlert>
          <div v-else-if="!diffDialog.source_only.length && !diffDialog.target_only.length" class="text-success">无差异</div>
          <VRow v-else dense>
            <VCol cols="12" md="6">
              <div class="text-caption text-medium-emphasis mb-1">仅来源有</div>
              <div v-if="!diffDialog.source_only.length" class="text-body-2 text-medium-emphasis">—</div>
              <VChip v-for="name in diffDialog.source_only" :key="name" size="small" class="ma-1" color="warning">{{ name }}</VChip>
            </VCol>
            <VCol cols="12" md="6">
              <div class="text-caption text-medium-emphasis mb-1">仅目标有</div>
              <div v-if="!diffDialog.target_only.length" class="text-body-2 text-medium-emphasis">—</div>
              <VChip v-for="name in diffDialog.target_only" :key="name" size="small" class="ma-1" color="info">{{ name }}</VChip>
            </VCol>
          </VRow>
        </VCardText>
        <VCardActions class="justify-end">
          <VBtn variant="text" @click="diffDialog.visible = false">关闭</VBtn>
        </VCardActions>
      </VCard>
    </VDialog>

    <VSnackbar v-model="snackbar.show" :color="snackbar.color" timeout="3500" location="bottom">
      {{ snackbar.message }}
    </VSnackbar>
  </div>
</template>
