<script lang="ts">
/** 导航目标与合同一致：today/list/records/search/ai；设置另发 openSettings。 */
export type AppNavTarget = 'today' | 'list' | 'records' | 'search' | 'ai'
export const APP_NAV_PRIMARY: readonly AppNavTarget[] = ['today', 'list', 'records', 'ai'] as const
export const APP_NAV_UTILITY: readonly AppNavTarget[] = ['search'] as const
</script>

<script setup lang="ts">
import { computed } from 'vue'
import StatusPill from './ui/StatusPill.vue'
// 澄空周历：水流环带，应用导航与 favicon 共用可维护矢量源。
import brandIcon from '../assets/pgo-blue-week.svg'

/**
 * AppNavigation：内容级透明顶栏主导航（已接入 App.vue）。
 * - 选中项为半透明圆角底；720px 宽度仍保留文字标签，不横向溢出。
 * - 系统标题栏与窗口控制由原生层保留，本组件不做窗口装饰、不进标题栏。
 * - 导航点击一律发 navigate 交父级做草稿/离开保护；本组件不因草稿标志禁用导航。
 */
const props = withDefaults(defineProps<{
  /** 当前视图 id（today/list/records/search/ai 或父级其他视图） */
  active: string
  /** 有在途操作时为 true；仅作状态提示，不用于禁用导航 */
  pending?: boolean
  /** 草稿/操作状态键：clean|busy|unsaved|saved-draft|failed|unknown（未识别键原样显示） */
  draftStatus?: string
}>(), { pending: false, draftStatus: 'clean' })

const emit = defineEmits<{
  /** 目标限于 today/list/records/search/ai；是否放行由父级决定 */
  navigate: [target: AppNavTarget]
  openSettings: []
}>()

interface NavItem { id: AppNavTarget; label: string; hint: string; path: string }
const primaryItems: NavItem[] = [
  { id: 'today', label: '日程', hint: '日程：今天与近期安排', path: 'M4 5h16v15H4z M8 10h8 M8 14h5' },
  { id: 'list', label: '目标', hint: '目标：查看与推进已保存目标', path: 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18 M12 8a4 4 0 1 0 0 8a4 4 0 0 0 0-8' },
  { id: 'records', label: '成长记录', hint: '成长记录：原文、事实与阶段回顾', path: 'M6 3h9l3 3v15H6z M14 3v5h4 M9 12h6 M9 16h6' },
  { id: 'ai', label: 'AI助手', hint: 'AI助手：在目标、记录、恢复中获取候选建议（不是服务配置）', path: 'M12 4l1.7 4.6L18 10.5l-4.3 1.9L12 17l-1.7-4.6L6 10.5l4.3-1.9z' },
]
const utilityItems: NavItem[] = [
  { id: 'search', label: '搜索', hint: '搜索：目标、任务与记录', path: 'M11 4a7 7 0 1 0 0 14a7 7 0 0 0 0-14 M20 20l-4-4' },
]
const settingsHint = '设置：AI服务、凭据与数据管理等配置（不含本次AI候选）'

const showDraftPill = computed(() => !!props.draftStatus && props.draftStatus !== 'clean')
function go(target: AppNavTarget) {
  // 不自行判断能否离开：交父级处理草稿保护，并在需要时给出解释。
  emit('navigate', target)
}
</script>

<template>
  <header class="pgo-nav">
    <!-- 用户明确更正为 B：澄空周历。旧图标保留为历史。 -->
    <div class="pgo-nav__brand" aria-label="PersonalGrowthOS">
      <img class="pgo-nav__brand-mark" :src="brandIcon" alt="" aria-hidden="true" />
      <span class="pgo-nav__brand-text">
        <span class="pgo-nav__brand-name">PersonalGrowthOS</span>
        <small class="pgo-nav__brand-tag">让计划适应你的生活</small>
      </span>
    </div>

    <nav class="pgo-nav__primary" aria-label="主要功能">
      <button v-for="item in primaryItems" :key="item.id" type="button" class="pgo-nav__item"
        :class="{ 'is-active': active === item.id }"
        :aria-current="active === item.id ? 'page' : undefined" :title="item.hint" @click="go(item.id)">
        <svg class="pgo-nav__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="item.path" /></svg>
        <span class="pgo-nav__label">{{ item.label }}</span>
      </button>
    </nav>

    <div class="pgo-nav__utility">
      <StatusPill v-if="pending" status="busy" class="pgo-nav__status" />
      <StatusPill v-else-if="showDraftPill" :status="draftStatus" class="pgo-nav__status" />
      <button v-for="item in utilityItems" :key="item.id" type="button" class="pgo-nav__item"
        :class="{ 'is-active': active === item.id }"
        :aria-current="active === item.id ? 'page' : undefined" :title="item.hint" @click="go(item.id)">
        <svg class="pgo-nav__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path :d="item.path" /></svg>
        <span class="pgo-nav__label">{{ item.label }}</span>
      </button>
      <button type="button" class="pgo-nav__item" :class="{ 'is-active': active === 'settings' || active === 'data' }" :title="settingsHint" @click="emit('openSettings')">
        <svg class="pgo-nav__icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h4 M10 7h10 M4 12h10 M16 12h4 M4 17h7 M13 17h7 M8 5.2v3.6 M14 10.2v3.6 M11 15.2v3.6" /></svg>
        <span class="pgo-nav__label">设置</span>
      </button>
    </div>
  </header>
</template>

<style scoped>
/* 透明内容顶栏：自身不铺底色，由页面画布衬托；系统标题栏在其上方由原生保留 */
.pgo-nav {
  display: flex; align-items: center; gap: 18px;
  min-height: 56px; padding: 8px 24px;
  background: transparent;
}
.pgo-nav__brand { display: flex; align-items: center; gap: 10px; flex: 0 1 auto; min-width: 0; }
.pgo-nav__brand-mark { width: 28px; height: 28px; flex: none; border-radius: 8px; display: block; }
.pgo-nav__brand-text { display: flex; flex-direction: column; min-width: 0; line-height: 1.25; }
.pgo-nav__brand-name {
  font-size: 14px; font-weight: 650; color: var(--ink-strong, #111827); letter-spacing: .01em;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.pgo-nav__brand-tag { font-size: 11px; font-weight: 400; color: var(--muted, #6b7280); white-space: nowrap; }

.pgo-nav__primary { display: flex; align-items: center; gap: 4px; min-width: 0; flex: 1 1 auto; }
.pgo-nav__utility { display: flex; align-items: center; gap: 4px; margin-left: auto; flex: 0 0 auto; }
.pgo-nav__status { margin-right: 6px; }

.pgo-nav__item {
  display: inline-flex; align-items: center; gap: 7px; flex: none;
  min-height: 40px; padding: 8px 13px;
  border: 1px solid transparent; border-radius: 999px;
  background: transparent; color: var(--pgo-nav-ink, #414b5a);
  font-size: 13.5px; font-weight: 500; white-space: nowrap; cursor: pointer;
}
.pgo-nav__item:hover { background: var(--pgo-nav-hover, rgba(17, 24, 39, .06)); color: var(--ink-strong, #111827); }
/* 选中态：半透明圆角底，不做左侧色条 */
.pgo-nav__item.is-active {
  background: var(--pgo-nav-active-bg, rgba(37, 99, 235, .12));
  color: var(--pgo-nav-active-ink, #1d4ed8); font-weight: 600;
}
.pgo-nav__item:focus-visible { outline: 3px solid #93b4f8; outline-offset: 2px; }
.pgo-nav__icon { width: 17px; height: 17px; flex: none; }
.pgo-nav__label { overflow-wrap: anywhere; }

/* 720 及更窄：两行布局（品牌+状态在上，主导航整行在下），全部文字标签保留，不横向溢出 */
@media (max-width: 900px) {
  .pgo-nav { gap: 12px; padding: 8px 16px; }
  .pgo-nav__brand-tag { display: none; }
  .pgo-nav__item { padding: 8px 10px; gap: 6px; font-size: 13px; }
}
@media (max-width: 760px) {
  .pgo-nav { flex-wrap: wrap; gap: 8px 8px; padding: 8px 12px 10px; min-height: 52px; }
  .pgo-nav__brand { order: 1; }
  .pgo-nav__utility { order: 2; margin-left: auto; }
  .pgo-nav__primary { order: 3; flex-basis: 100%; flex-wrap: wrap; gap: 2px; }
  .pgo-nav__brand-mark { width: 26px; height: 26px; }
  .pgo-nav__brand-name { font-size: 13px; }
  .pgo-nav__item { padding: 8px 8px; gap: 5px; font-size: 13px; min-height: 38px; }
  .pgo-nav__icon { width: 16px; height: 16px; }
  .pgo-nav__status { margin-right: 2px; }
}
@media (prefers-reduced-motion: reduce) {
  .pgo-nav__item { transition: none; }
}
</style>
