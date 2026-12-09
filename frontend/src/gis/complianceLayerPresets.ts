import type { VectorStyle } from './contracts';

export type ComplianceLayerRole =
  | 'site'
  | 'buffer_zone'
  | 'overlap_conflict'
  | 'net_usable'
  | 'baseline_feature';

export type ComplianceLayerGroupKey = 'baseline' | 'site' | 'result';

export interface ComplianceLayerRoleMeta {
  role: ComplianceLayerRole;
  label: string;
  shortLabel: string;
  group: ComplianceLayerGroupKey;
  accentHex: string;
}

/**
 * 合规审查图层规范样式预设（全部颜色严格遵循 styleContract.ts 的 #RRGGBB 校验）
 */
export const COMPLIANCE_LAYER_STYLES: Record<ComplianceLayerRole, VectorStyle> = {
  site: {
    stroke: { color: '#2563eb', width: 2.5, opacity: 1 },
    fill: { color: '#2563eb', opacity: 0.12 },
    radius: 6,
  },
  buffer_zone: {
    stroke: { color: '#f59e0b', width: 2, opacity: 0.95 },
    fill: { color: '#fbbf24', opacity: 0.25 },
    radius: 6,
  },
  overlap_conflict: {
    stroke: { color: '#dc2626', width: 2.5, opacity: 1 },
    fill: { color: '#ef4444', opacity: 0.45 },
    radius: 6,
  },
  net_usable: {
    stroke: { color: '#16a34a', width: 2, opacity: 0.95 },
    fill: { color: '#22c55e', opacity: 0.30 },
    radius: 6,
  },
  baseline_feature: {
    stroke: { color: '#06b6d4', width: 2, opacity: 0.9 },
    fill: { color: '#06b6d4', opacity: 0.16 },
    radius: 5,
  },
};

export const COMPLIANCE_ROLE_META: Record<ComplianceLayerRole, ComplianceLayerRoleMeta> = {
  site: {
    role: 'site',
    label: '待审拟建地块',
    shortLabel: '待审地块',
    group: 'site',
    accentHex: COMPLIANCE_LAYER_STYLES.site.stroke.color,
  },
  buffer_zone: {
    role: 'buffer_zone',
    label: '安全退距管控带',
    shortLabel: '管控带',
    group: 'result',
    accentHex: COMPLIANCE_LAYER_STYLES.buffer_zone.stroke.color,
  },
  overlap_conflict: {
    role: 'overlap_conflict',
    label: '违规压占冲突区',
    shortLabel: '压占冲突',
    group: 'result',
    accentHex: COMPLIANCE_LAYER_STYLES.overlap_conflict.stroke.color,
  },
  net_usable: {
    role: 'net_usable',
    label: '扣减后合规净用地',
    shortLabel: '合规净用地',
    group: 'result',
    accentHex: COMPLIANCE_LAYER_STYLES.net_usable.stroke.color,
  },
  baseline_feature: {
    role: 'baseline_feature',
    label: '管控底图要素',
    shortLabel: '底图要素',
    group: 'baseline',
    accentHex: COMPLIANCE_LAYER_STYLES.baseline_feature.stroke.color,
  },
};

const EXPLICIT_PREFIX_RULES: Array<{ role: ComplianceLayerRole; pattern: RegExp }> = [
  { role: 'overlap_conflict', pattern: /^\[压占冲突\]/i },
  { role: 'net_usable', pattern: /^\[合规净用地\]/i },
  { role: 'buffer_zone', pattern: /^\[(?:安全)?(?:退距)?管控带\]|^\[退距\]|^\[控制区\]/i },
  { role: 'site', pattern: /^\[待审地块\]/i },
  {
    role: 'site',
    pattern: /^(?:site|parcel)(?:[_\s-](?!.*(?:buffer|setback|usable|overlap|intersection|difference)).*)?\.(?:geojson|json|shp|zip)$/i,
  },
  {
    role: 'site',
    pattern: /^(?!.*(?:压占|冲突|违规|净用地|净地|合规用地|可用地|管控带|控制区|缓冲|退距|红线|overlap|intersection|buffer|setback|usable|difference)).*(?:拟建(?:用地|地块|项目)|待审(?:用地|地块))/i,
  },
];

const OVERLAP_PATTERNS = [
  /压占/,
  /冲突/,
  /违规/,
  /\boverlap\b/i,
  /\bconflict\b/i,
  /\bintersection\b/i,
];

const NET_USABLE_PATTERNS = [
  /净用地/,
  /净地/,
  /合规用地/,
  /可用地/,
  /\bnet\s+usable\b/i,
  /\busable\b/i,
  /\bdifference\b/i,
];

const BUFFER_ZONE_PATTERNS = [
  /管控带/,
  /缓冲/,
  /退距/,
  /控制区/,
  /\bbuffer\b/i,
  /\bsetback\b/i,
];

const SITE_PATTERNS = [
  /待审/,
  /拟建/,
  /选址地块/,
  /地块/,
  /\bsite\b/i,
  /\bparcel\b/i,
];

/**
 * 根据图层名前缀或关键词确定性归类合规图层角色。
 * 优先级：显式前缀/地块文件名 > 压占冲突 > 合规净用地 > 安全管控带 > 待审地块 > 管控底图要素。
 */
export function classifyComplianceLayerRole(layerName: string): ComplianceLayerRole {
  const normalized = (layerName || '').trim();
  if (!normalized) {
    return 'baseline_feature';
  }
  for (const rule of EXPLICIT_PREFIX_RULES) {
    if (rule.pattern.test(normalized)) {
      return rule.role;
    }
  }
  const tokenized = normalized.replace(/[_\-.]+/g, ' ');
  if (OVERLAP_PATTERNS.some((pattern) => pattern.test(tokenized))) {
    return 'overlap_conflict';
  }
  if (NET_USABLE_PATTERNS.some((pattern) => pattern.test(tokenized))) {
    return 'net_usable';
  }
  if (BUFFER_ZONE_PATTERNS.some((pattern) => pattern.test(tokenized))) {
    return 'buffer_zone';
  }
  if (SITE_PATTERNS.some((pattern) => pattern.test(tokenized))) {
    return 'site';
  }
  return 'baseline_feature';
}
