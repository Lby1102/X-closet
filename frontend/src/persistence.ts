/**
 * 本地状态持久化：页面位置、推荐表单、推荐结果与历史记录。
 *
 * 之前这些都只活在组件 state 里：切到「反馈」页会卸载推荐页，结果当场消失；
 * 刷新页面则连页面位置都回到衣橱。这里统一收口到 localStorage：
 *
 * - 键带版本前缀，未来结构调整时旧数据会被安全忽略，而不是读出半截脏数据；
 * - 所有读写都 try/catch（隐私模式、配额满、JSON 损坏都不能白屏）；
 * - 历史只保留最近 N 条，避免无限增长。
 */

import type { Outfit, Recommendation, RecommendationRequest } from './wardrobe';

const PREFIX = 'xcloset:v1';
const HISTORY_LIMIT = 8;

function key(name: string) {
  return `${PREFIX}:${name}`;
}

function read<T>(name: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key(name));
    if (raw === null) return fallback;
    // 这里不能要求 parsed 是对象：页面位置就是一个普通字符串。
    // 每个 load* 函数各自负责校验形状。
    const parsed = JSON.parse(raw) as T;
    return parsed === undefined ? fallback : parsed;
  } catch {
    return fallback;
  }
}

function write(name: string, value: unknown): void {
  try {
    window.localStorage.setItem(key(name), JSON.stringify(value));
  } catch {
    // 存不下就不存：持久化是增强，不能影响主流程。
  }
}

function remove(name: string): void {
  try {
    window.localStorage.removeItem(key(name));
  } catch {
    // ignore
  }
}

export type PageId =
  'wardrobe' | 'recommendation' | 'preferences' | 'feedback' | 'planning' | 'assistant' | 'tryon';

const PAGES: readonly PageId[] = [
  'wardrobe',
  'recommendation',
  'preferences',
  'feedback',
  'planning',
  'assistant',
  'tryon',
];

export function loadPage(): PageId {
  const value = read<string>('page', 'wardrobe');
  return (PAGES as readonly string[]).includes(value) ? (value as PageId) : 'wardrobe';
}

export function savePage(page: PageId): void {
  write('page', page);
}

export interface SavedRecommendation {
  recommendation: Recommendation;
  /** 生成这次推荐的输入，重新打开时能还原表单。 */
  form: RecommendationRequest | null;
  /** ISO 时间戳，用于历史列表排序与展示。 */
  savedAt: string;
}

export function loadCurrentRecommendation(): SavedRecommendation | null {
  const value = read<SavedRecommendation | null>('recommendation:current', null);
  return value && Array.isArray(value.recommendation?.outfits) ? value : null;
}

export function saveCurrentRecommendation(value: SavedRecommendation | null): void {
  if (value) write('recommendation:current', value);
  else remove('recommendation:current');
}

export function loadForm(): RecommendationRequest | null {
  const value = read<RecommendationRequest | null>('recommendation:form', null);
  return value && typeof value.city === 'string' && typeof value.date === 'string' ? value : null;
}

export function saveForm(form: RecommendationRequest): void {
  write('recommendation:form', form);
}

export interface HistoryEntry {
  recommendationId: string;
  outfitCount: number;
  city: string;
  date: string;
  scene: RecommendationRequest['scene'];
  savedAt: string;
  outfits: Outfit[];
  warnings: string[];
}

export function loadHistory(): HistoryEntry[] {
  const value = read<HistoryEntry[]>('recommendation:history', []);
  if (!Array.isArray(value)) return [];
  return value.filter(
    (entry): entry is HistoryEntry =>
      Boolean(entry) &&
      typeof entry.recommendationId === 'string' &&
      Array.isArray(entry.outfits) &&
      typeof entry.savedAt === 'string',
  );
}

export function pushHistory(entry: Omit<HistoryEntry, 'savedAt'> & { savedAt?: string }): HistoryEntry[] {
  const savedAt = entry.savedAt ?? new Date().toISOString();
  const next: HistoryEntry = { ...entry, savedAt };
  const existing = loadHistory().filter((item) => item.recommendationId !== entry.recommendationId);
  const merged = [next, ...existing].slice(0, HISTORY_LIMIT);
  write('recommendation:history', merged);
  return merged;
}

export function clearHistory(): HistoryEntry[] {
  remove('recommendation:history');
  return [];
}

export function formatSavedAt(value: string): string {
  const time = new Date(value);
  if (Number.isNaN(time.getTime())) return '';
  const now = Date.now();
  const minutes = Math.round((now - time.getTime()) / 60000);
  if (minutes < 1) return '刚刚';
  if (minutes < 60) return `${minutes} 分钟前`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} 小时前`;
  return time.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' });
}
