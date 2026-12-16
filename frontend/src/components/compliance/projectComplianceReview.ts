import type { Citation } from '../../types';
import type { UserVectorLayerState } from '../../gis/contracts';
import {
  classifyComplianceLayerRole,
  COMPLIANCE_LAYER_STYLES,
} from '../../gis/complianceLayerPresets';
import type { AgentEvidenceItem, AgentToolItem, AgentTurnViewModel } from '../agent/types';
import type {
  ComplianceLayerBinding,
  ComplianceReviewPanelModel,
  ComplianceRuleEvidence,
  ComplianceSpatialMetrics,
  ComplianceStepKey,
  ComplianceStepState,
  ComplianceStepStatus,
  ComplianceVerdict,
  ConstraintRigidity,
} from './types';

export interface ProjectComplianceReviewInput {
  turn: AgentTurnViewModel | null | undefined;
  citations?: Citation[];
  userLayers?: UserVectorLayerState[];
  activeRegionName?: string | null;
  layersCleared?: boolean;
  originalQuery?: string | null;
}

export interface ProjectedComplianceSpatialMetrics extends ComplianceSpatialMetrics {
  boundaryBasisNotes?: string[];
}

export interface ProjectedComplianceReviewModel extends ComplianceReviewPanelModel {
  metrics: ProjectedComplianceSpatialMetrics | null;
  originalQuery?: string;
}

const RULE_TOOLS = new Set([
  'retrieve_kb',
  'reuse_evidence',
  'list_applicable_standards',
  'search_documents',
  'get_document',
]);

const BASELINE_TOOLS = new Set([
  'query_geospatial_data',
  'import_vector_dataset',
  'inspect_layer_features',
  'get_feature_geometry',
  'select_region',
]);

const SPATIAL_TOOLS = new Set([
  'create_buffer',
  'spatial_overlay',
  'query_spatial_relation',
]);

const RENDER_TOOLS = new Set([
  'render_geojson_layer',
  'set_vector_style',
  'fit_vector_layer',
]);

const COMPLIANCE_SIGNAL_TOOLS = new Set([
  'create_buffer',
  'spatial_overlay',
  'query_geospatial_data',
  'render_geojson_layer',
]);

const STANDARD_CODE_REGEX =
  /\b(?:GB|DB\d+|CJJ|JTG|SL|TD|HJ|DL|GWY|ZRB)(?:\/[A-Z]+)?(?:(?:\s+|-)(?=[A-Z0-9.-]*\d)[A-Z0-9]+(?:[.-][A-Z0-9]+)*|\d+(?:[.-][A-Z0-9]+)*)/i;
const DISTANCE_METERS_REGEX = /(\d+(?:\.\d+)?)\s*(?:米|m\b)/gi;

export const extractStandardCode = (text: string): string | undefined => {
  const match = (text || '').match(STANDARD_CODE_REGEX);
  return match ? match[0].trim() : undefined;
};

const asNonEmptyString = (value: unknown): string | undefined =>
  typeof value === 'string' && value.trim().length > 0 ? value.trim() : undefined;

const parseAuthoritativeRigidity = (value: unknown): ConstraintRigidity | undefined => {
  if (typeof value !== 'string') return undefined;
  const normalized = value.trim().toUpperCase();
  if (
    normalized === 'HARD_VETO' ||
    normalized === 'DEDUCTIBLE_SETBACK' ||
    normalized === 'ADVISORY'
  ) {
    return normalized;
  }
  return undefined;
};

const extractPreferredDistanceMeters = (
  excerpt: string,
  bufferDistancesM: number[],
  fallbackBufferDistanceM?: number,
  allowFallback = true,
): number | undefined => {
  const matches = Array.from(excerpt.matchAll(DISTANCE_METERS_REGEX))
    .map((m) => Number(m[1]))
    .filter((v) => Number.isFinite(v) && v > 0);
  if (matches.length > 0) {
    const matchedActive = bufferDistancesM.find((d) => matches.some((m) => Math.abs(m - d) < 1e-6));
    if (matchedActive !== undefined) {
      return matchedActive;
    }
    return matches[0];
  }
  if (!allowFallback || bufferDistancesM.length > 1) {
    return undefined;
  }
  return fallbackBufferDistanceM;
};

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const asFiniteNumber = (value: unknown): number | undefined => {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return undefined;
};

const round2 = (value: number): number => Math.round(value * 100) / 100;

export const sanitizeClauseSummary = (raw: string): string => {
  if (!raw) return '';
  const cleaned = raw
    // Strip valid HTML/XML tags (e.g. <table><tr><td ...>) without deleting math inequalities like "<100m 且 >24m"
    .replace(/<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s+[^<>]*)?\/?>/g, ' ')
    // Strip Markdown heading prefixes, bold/italic markers, and table pipes
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/[*_`~]/g, '')
    .replace(/\|/g, ' ')
    // Normalize common LaTeX distance/unit fragments into readable text
    .replace(/\\mathrm\{([^}]*)\}/g, '$1')
    .replace(/\^\{?\\sim\}?/g, '~')
    .replace(/\$/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return cleaned.length > 160 ? `${cleaned.slice(0, 159)}…` : cleaned;
};

export const formatComplianceArea = (areaM2: number): string => {
  const safe = Math.max(0, Number.isFinite(areaM2) ? areaM2 : 0);
  if (safe >= 10_000) {
    const ha = (safe / 10_000).toFixed(2);
    return `${ha} 公顷 (${Math.round(safe).toLocaleString('zh-CN')} m²)`;
  }
  return `${safe.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} m²`;
};

const extractToolItems = (turn: AgentTurnViewModel | null | undefined): AgentToolItem[] => {
  if (!turn?.items?.length) return [];
  return turn.items.filter((item): item is AgentToolItem => item.kind === 'tool');
};

const resolveStepStatus = (tools: AgentToolItem[], matcher: Set<string>): ComplianceStepState => {
  const matched = tools.filter((tool) => matcher.has(tool.toolName));
  if (matched.length === 0) return 'pending';
  if (matched.some((tool) => tool.status === 'running' || tool.status === 'waiting_browser')) {
    return 'running';
  }
  if (matched.some((tool) => tool.status === 'succeeded')) {
    return 'completed';
  }
  if (matched.some((tool) => tool.status === 'failed' || tool.status === 'cancelled')) {
    return 'failed';
  }
  return 'pending';
};

const buildSteps = (tools: AgentToolItem[]): ComplianceStepStatus[] => {
  const defs: Array<{ key: ComplianceStepKey; label: string; set: Set<string> }> = [
    { key: 'rules', label: '查规范', set: RULE_TOOLS },
    { key: 'baseline', label: '查底图', set: BASELINE_TOOLS },
    { key: 'spatial', label: '空间计算', set: SPATIAL_TOOLS },
    { key: 'render', label: '分层渲染', set: RENDER_TOOLS },
  ];

  return defs.map((def) => {
    const matched = tools.filter((tool) => def.set.has(tool.toolName));
    const succeededCount = matched.filter((tool) => tool.status === 'succeeded').length;
    const detail =
      matched.length > 0 ? `${succeededCount}/${matched.length} 项` : undefined;
    return {
      key: def.key,
      label: def.label,
      status: resolveStepStatus(tools, def.set),
      detail,
    };
  });
};

const PROVINCE_CODE_NAMES: Record<string, string> = {
  '11': '北京市',
  '12': '天津市',
  '13': '河北省',
  '14': '山西省',
  '15': '内蒙古自治区',
  '21': '辽宁省',
  '22': '吉林省',
  '23': '黑龙江省',
  '31': '上海市',
  '32': '江苏省',
  '33': '浙江省',
  '34': '安徽省',
  '35': '福建省',
  '36': '江西省',
  '37': '山东省',
  '41': '河南省',
  '42': '湖北省',
  '43': '湖南省',
  '44': '广东省',
  '45': '广西壮族自治区',
  '46': '海南省',
  '50': '重庆市',
  '51': '四川省',
  '52': '贵州省',
  '53': '云南省',
  '54': '西藏自治区',
  '61': '陕西省',
  '62': '甘肃省',
  '63': '青海省',
  '64': '宁夏回族自治区',
  '65': '新疆维吾尔自治区',
};

const inferRegionScope = (title: string, excerpt: string, activeRegionName?: string | null): string => {
  const combined = `${title} ${excerpt}`;
  const dbMatch = combined.match(/\bDB(\d{2,6})(?:\/T)?\b/i);
  if (dbMatch) {
    const code = dbMatch[1];
    const provName = PROVINCE_CODE_NAMES[code.slice(0, 2)];
    if (provName) {
      return `${provName} (DB${code})`;
    }
    return `地方标准 (DB${code})`;
  }
  if (/GB(?:\/T)?\b|GWY|ZRB|国家标准|公路安全保护条例|铁路安全管理条例|国务院|自然资源部|全国/i.test(combined)) {
    return '全国 (GB/法规)';
  }
  if (activeRegionName) return activeRegionName;
  return '适用规范';
};

const inferParameterName = (title: string, excerpt: string): string => {
  const combined = `${title} ${excerpt}`;
  if (/公路|高速/.test(combined)) return '公路建筑控制区退距';
  if (/铁路/.test(combined)) return '铁路线路安全保护区退距';
  if (/河道|水域|蓝线/.test(combined)) return '河道管理范围退距';
  if (/生态|红线/.test(combined)) return '生态保护红线管控';
  return '安全退距 / 管控要求';
};

const HARD_VETO_TARGET_PATTERN =
  '(?:生态保护红线|生态红线|红线|永久基本农田|饮用水(?:水)?源一级(?:保护区)?|一级保护区|自然保护区核心区|行洪区|禁止建设区|禁建区|DEMO-ECO)';

const FACTUAL_NEGATED_HARD_VETO_REGEX = new RegExp(
  `(?:(?:未曾?|并未|尚未|均未|均不|没有|不存在|不)(?:涉及|压占|占用|触及|位于|处于|落入|进入|包含|含有|含|穿越|经过|在|属于|属)|(?:无|未见|未发现|不存在))(?:任何|明显)?[^，。；,;！!？?\\n]{0,12}?${HARD_VETO_TARGET_PATTERN}(?:(?:[、及和与或]|以及)[^，。；,;！!？?\\n]{0,6}?${HARD_VETO_TARGET_PATTERN})*`,
  'gi',
);

const HARD_VETO_KEYWORD_REGEX =
  /生态保护红线|生态红线|永久基本农田|饮用水(?:水)?源一级(?:保护区)?|一级保护区|自然保护区核心区|行洪区|禁止建设区|禁建区|DEMO-ECO/i;

export const inferConstraintRigidity = (text: string): ConstraintRigidity => {
  const sanitized = (text || '').replace(FACTUAL_NEGATED_HARD_VETO_REGEX, ' ');
  if (HARD_VETO_KEYWORD_REGEX.test(sanitized)) {
    return 'HARD_VETO';
  }
  if (/公路|高速|铁路|河道|管控带|缓冲|退距|建筑控制区|安全保护区/i.test(sanitized)) {
    return 'DEDUCTIBLE_SETBACK';
  }
  return 'ADVISORY';
};

type ConstraintDomain = 'highway' | 'railway' | 'river' | 'utility' | 'prohibition';

const inferConstraintDomain = (text: string): ConstraintDomain | undefined => {
  const sanitized = (text || '').replace(FACTUAL_NEGATED_HARD_VETO_REGEX, ' ');
  if (HARD_VETO_KEYWORD_REGEX.test(sanitized) || /ecological_redline|farmland|core_zone/i.test(sanitized)) {
    return 'prohibition';
  }
  if (/公路|高速|国道|省道|县道|乡道|highway|expressway|road/i.test(sanitized)) {
    return 'highway';
  }
  if (/铁路|高铁|普铁|railway|rail/i.test(sanitized)) {
    return 'railway';
  }
  if (/河道|河流|水域|蓝线|堤防|river|waterway/i.test(sanitized)) {
    return 'river';
  }
  if (/管线|管道|高压|电力|pipeline|power/i.test(sanitized)) {
    return 'utility';
  }
  return undefined;
};

interface BufferRecord {
  distanceM: number;
  geometryRef?: string;
  sourceEvidenceId?: string;
  constraintSubject?: string;
  halfWidthM?: number;
  effectiveDistanceM?: number;
  boundaryBasis?: string;
}

const extractBufferInfo = (tools: AgentToolItem[]) => {
  const bufferTools = tools.filter((tool) => tool.toolName === 'create_buffer');
  const bufferDistancesM: number[] = [];
  const sourceEvidenceIds: string[] = [];
  const bufferRecords: BufferRecord[] = [];
  const boundaryBasisNotes: string[] = [];
  let hasFailedBuffer = false;
  let hasDefaultCenterlineBuffer = false;

  for (const tool of bufferTools) {
    if (tool.status === 'failed') {
      hasFailedBuffer = true;
      continue;
    }
    if (tool.status === 'cancelled') {
      continue;
    }
    const rawOutput = asRecord(tool.output);
    const output = asRecord(rawOutput?.result) ?? rawOutput;
    const args = asRecord(tool.arguments);
    const dist =
      asFiniteNumber(output?.distance_m) ??
      asFiniteNumber(output?.distance) ??
      asFiniteNumber(args?.distance_m) ??
      asFiniteNumber(args?.distance);
    const geometryRef =
      asNonEmptyString(output?.geometry_ref) ?? asNonEmptyString(rawOutput?.geometry_ref);
    const evId =
      asNonEmptyString(output?.source_evidence_id) ??
      asNonEmptyString(args?.source_evidence_id);
    const subject =
      asNonEmptyString(output?.constraint_subject) ??
      asNonEmptyString(args?.constraint_subject) ??
      asNonEmptyString(output?.constraint_label) ??
      asNonEmptyString(output?.label);
    const halfWidth = asFiniteNumber(output?.half_width_m) ?? asFiniteNumber(args?.half_width_m);
    const effDist = asFiniteNumber(output?.effective_distance_m);
    const boundaryBasis =
      asNonEmptyString(output?.boundary_basis) ?? asNonEmptyString(args?.boundary_basis);

    if (dist !== undefined && dist > 0) {
      if (!bufferDistancesM.includes(dist)) {
        bufferDistancesM.push(dist);
      }
      bufferRecords.push({
        distanceM: dist,
        geometryRef,
        sourceEvidenceId: evId,
        constraintSubject: subject,
        halfWidthM: halfWidth,
        effectiveDistanceM: effDist,
        boundaryBasis,
      });
    }

    if (halfWidth !== undefined && halfWidth > 0) {
      const total = effDist ?? (dist !== undefined ? dist + halfWidth : halfWidth);
      const note = subject
        ? `${subject}含中心线半幅修正 +${halfWidth} m（实际缓冲半径 ${total} m）`
        : `含中心线半幅修正 +${halfWidth} m（实际缓冲半径 ${total} m）`;
      if (!boundaryBasisNotes.includes(note)) {
        boundaryBasisNotes.push(note);
      }
    } else if (boundaryBasis) {
      const normalizedBasis = boundaryBasis.toLowerCase();
      if (normalizedBasis === 'right_of_way_edge') {
        const note = subject ? `${subject}按用地外缘边界起算` : '按用地外缘边界起算';
        if (!boundaryBasisNotes.includes(note)) {
          boundaryBasisNotes.push(note);
        }
      } else if (normalizedBasis === 'input_geometry_boundary') {
        const note = subject ? `${subject}按输入几何边界起算` : '按输入几何边界起算';
        if (!boundaryBasisNotes.includes(note)) {
          boundaryBasisNotes.push(note);
        }
      } else if (dist !== undefined && dist > 0) {
        hasDefaultCenterlineBuffer = true;
      }
    } else if (dist !== undefined && dist > 0) {
      hasDefaultCenterlineBuffer = true;
    }

    if (evId && !sourceEvidenceIds.includes(evId)) {
      sourceEvidenceIds.push(evId);
    }
  }

  if (boundaryBasisNotes.length === 0 && hasDefaultCenterlineBuffer) {
    boundaryBasisNotes.push('按矢量中心线起算（预审保守口径）');
  }

  const boundaryBasisNote =
    boundaryBasisNotes.length > 0 ? `几何基准：${boundaryBasisNotes.join('；')}` : undefined;

  return {
    bufferDistanceM: bufferDistancesM[0],
    bufferDistancesM,
    bufferRecords,
    sourceEvidenceId: sourceEvidenceIds[0],
    sourceEvidenceIds,
    hasFailedBuffer,
    boundaryBasisNote,
    boundaryBasisNotes,
  };
};

const inferConstraintLabel = (
  tool: AgentToolItem,
  index: number,
  matchedBufferDistanceM?: number
): string => {
  const args = asRecord(tool.arguments);
  const rawOutput = asRecord(tool.output);
  const output = asRecord(rawOutput?.result) ?? rawOutput;
  const candidateText = String(
    output?.constraint_label ??
      output?.label ??
      args?.constraint_label ??
      ''
  ).trim();
  if (candidateText) return candidateText;
  if (matchedBufferDistanceM !== undefined) {
    return `约束 ${index + 1} (${matchedBufferDistanceM}m 管控带)`;
  }
  return `空间管控约束 ${index + 1}`;
};

const extractMetrics = (
  tools: AgentToolItem[],
  bufferDistanceM?: number,
  bufferDistancesM: number[] = [],
  bufferRecords: BufferRecord[] = []
): {
  metrics: ComplianceSpatialMetrics | null;
  explicitOverlapping?: boolean;
  singleConstraintRigidity?: ConstraintRigidity;
  authoritativeConflictRigidity?: ConstraintRigidity;
  authoritativeHardVetoReasons: string[];
} => {
  const overlayTools = tools.filter(
    (tool) => tool.toolName === 'spatial_overlay' && tool.status === 'succeeded'
  );
  if (overlayTools.length === 0) {
    return { metrics: null, authoritativeHardVetoReasons: [] };
  }

  let initialSiteAreaM2: number | undefined;
  let lastDifferenceNetM2: number | undefined;
  let lastDeductedAreaM2: number | undefined;
  let lastDifferenceRigidity: ConstraintRigidity | undefined;
  let explicitOverlapping: boolean | undefined;
  const usedBufferIndices = new Set<number>();
  const authoritativeHardVetoReasons: string[] = [];
  const intersections: Array<{
    label: string;
    overlapAreaM2: number;
    overlapRatioPct?: number;
    netUsableAreaM2?: number;
    bufferDistanceM?: number;
    sourceEvidenceId?: string;
    explicitRigidity?: ConstraintRigidity;
    rigidity: ConstraintRigidity;
  }> = [];

  for (const tool of overlayTools) {
    const args = asRecord(tool.arguments);
    const rawOutput = asRecord(tool.output);
    const output = asRecord(rawOutput?.result) ?? rawOutput;
    if (!output) continue;

    const operation = String(output.operation ?? args?.operation ?? '').toLowerCase();
    const explicitRigidity =
      parseAuthoritativeRigidity(output.rigidity_tier) ??
      parseAuthoritativeRigidity(rawOutput?.rigidity_tier);
    const leftArea = asFiniteNumber(output.left_area_m2) ?? asFiniteNumber(output.site_area_m2);
    if (initialSiteAreaM2 === undefined && leftArea !== undefined && leftArea >= 0) {
      initialSiteAreaM2 = leftArea;
    }

    if (typeof output.is_overlapping === 'boolean') {
      explicitOverlapping = explicitOverlapping === true || output.is_overlapping;
    }

    if (operation === 'intersection' || output.overlap_area_m2 !== undefined) {
      const overlap = asFiniteNumber(output.overlap_area_m2) ?? asFiniteNumber(output.area_m2);
      const ratio = asFiniteNumber(output.overlap_ratio_pct);
      const net = asFiniteNumber(output.net_usable_area_m2);
      if (overlap !== undefined && overlap >= 0) {
        const idx = intersections.length;
        const rawLabel = String(
          output.constraint_label ?? output.label ?? args?.constraint_label ?? ''
        ).trim();
        const candidateGeomRefs = [
          asNonEmptyString(asRecord(args?.right)?.geometry_ref),
          asNonEmptyString(asRecord(args?.left)?.geometry_ref),
          asNonEmptyString(output.right_geometry_ref),
          asNonEmptyString(output.buffer_geometry_ref),
        ].filter((ref): ref is string => Boolean(ref));

        const explicitBufferDist =
          asFiniteNumber(output.buffer_distance_m) ?? asFiniteNumber(output.distance_m);
        let matchedBufferIdx = -1;
        let matchedBufferDistanceM: number | undefined;

        // 1. Exact geometry_ref binding to a create_buffer output
        if (candidateGeomRefs.length > 0) {
          matchedBufferIdx = bufferRecords.findIndex(
            (rec) => Boolean(rec.geometryRef && candidateGeomRefs.includes(rec.geometryRef))
          );
          if (matchedBufferIdx !== -1) {
            usedBufferIndices.add(matchedBufferIdx);
            matchedBufferDistanceM =
              explicitBufferDist !== undefined && explicitBufferDist > 0
                ? explicitBufferDist
                : bufferRecords[matchedBufferIdx].distanceM;
          }
        }

        // 2. Explicit distance on spatial_overlay output
        if (
          matchedBufferDistanceM === undefined &&
          explicitBufferDist !== undefined &&
          explicitBufferDist > 0
        ) {
          matchedBufferDistanceM = explicitBufferDist;
          const byDistIdx = bufferRecords.findIndex(
            (rec, i) => !usedBufferIndices.has(i) && Math.abs(rec.distanceM - explicitBufferDist) < 1e-6
          );
          if (byDistIdx !== -1) {
            matchedBufferIdx = byDistIdx;
            usedBufferIndices.add(byDistIdx);
          }
        }

        // 3. Planar prohibition zones (e.g. ecological_redline) have NO buffer distance
        const preliminaryRigidity =
          explicitRigidity ?? (rawLabel ? inferConstraintRigidity(rawLabel) : undefined);
        const rawDomain = rawLabel ? inferConstraintDomain(rawLabel) : undefined;
        const categoryText = String(
          output.constraint_category ?? output.category ?? ''
        ).toLowerCase();
        const isPlanarProhibition =
          matchedBufferDistanceM === undefined &&
          (preliminaryRigidity === 'HARD_VETO' ||
            output.is_buffer === false ||
            rawDomain === 'prohibition' ||
            categoryText === 'ecological_redline' ||
            categoryText === 'permanent_farmland');

        // 4. Match remaining non-planar constraints by label meters -> subject domain -> FIFO unused buffer
        if (matchedBufferDistanceM === undefined && !isPlanarProhibition && bufferRecords.length > 0) {
          if (rawLabel) {
            const labelMeters = Array.from(rawLabel.matchAll(DISTANCE_METERS_REGEX))
              .map((m) => Number(m[1]))
              .filter((v) => Number.isFinite(v) && v > 0);
            if (labelMeters.length > 0) {
              const unusedMatch = bufferRecords.findIndex(
                (rec, i) =>
                  !usedBufferIndices.has(i) &&
                  labelMeters.some((m) => Math.abs(m - rec.distanceM) < 1e-6)
              );
              const anyMatch =
                unusedMatch !== -1
                  ? unusedMatch
                  : bufferRecords.findIndex((rec) =>
                      labelMeters.some((m) => Math.abs(m - rec.distanceM) < 1e-6)
                    );
              if (anyMatch !== -1) {
                matchedBufferIdx = anyMatch;
                usedBufferIndices.add(anyMatch);
                matchedBufferDistanceM = bufferRecords[anyMatch].distanceM;
              }
            }
          }

          if (matchedBufferDistanceM === undefined && rawDomain) {
            const domainMatch = bufferRecords.findIndex(
              (rec, i) =>
                !usedBufferIndices.has(i) &&
                rec.constraintSubject &&
                inferConstraintDomain(rec.constraintSubject) === rawDomain
            );
            if (domainMatch !== -1) {
              matchedBufferIdx = domainMatch;
              usedBufferIndices.add(domainMatch);
              matchedBufferDistanceM = bufferRecords[domainMatch].distanceM;
            }
          }

          if (matchedBufferDistanceM === undefined) {
            const fifoIdx = bufferRecords.findIndex((rec, i) => {
              if (usedBufferIndices.has(i)) return false;
              if (rawDomain && rec.constraintSubject) {
                const bufDomain = inferConstraintDomain(rec.constraintSubject);
                if (bufDomain && bufDomain !== rawDomain) return false;
              }
              return true;
            });
            if (fifoIdx !== -1) {
              matchedBufferIdx = fifoIdx;
              usedBufferIndices.add(fifoIdx);
              matchedBufferDistanceM = bufferRecords[fifoIdx].distanceM;
            }
          }
        }

        const label = inferConstraintLabel(tool, idx, matchedBufferDistanceM);
        const resolvedRigidity = explicitRigidity ?? inferConstraintRigidity(label);
        const matchedSourceEvidenceId =
          asNonEmptyString(output.source_evidence_id) ??
          (matchedBufferIdx !== -1 ? bufferRecords[matchedBufferIdx].sourceEvidenceId : undefined);

        if (overlap > 0 && explicitRigidity === 'HARD_VETO') {
          const customReason =
            asNonEmptyString(output.hard_veto_reason) ?? asNonEmptyString(output.veto_reason);
          if (customReason && !authoritativeHardVetoReasons.includes(customReason)) {
            authoritativeHardVetoReasons.push(customReason);
          }
        }

        intersections.push({
          label,
          overlapAreaM2: overlap,
          overlapRatioPct: ratio,
          netUsableAreaM2: net,
          bufferDistanceM: matchedBufferDistanceM,
          sourceEvidenceId: matchedSourceEvidenceId,
          explicitRigidity,
          rigidity: resolvedRigidity,
        });
      }
    } else if (operation === 'difference') {
      const net = asFiniteNumber(output.net_usable_area_m2) ?? asFiniteNumber(output.area_m2);
      if (net !== undefined && net >= 0) {
        lastDifferenceNetM2 = net;
      }
      const deducted = asFiniteNumber(output.deducted_area_m2);
      if (deducted !== undefined && deducted >= 0) {
        lastDeductedAreaM2 = deducted;
      }
      if (explicitRigidity) {
        lastDifferenceRigidity = explicitRigidity;
      }
    }
  }

  if (
    initialSiteAreaM2 === undefined &&
    intersections.length === 0 &&
    lastDifferenceNetM2 === undefined
  ) {
    return { metrics: null, explicitOverlapping, authoritativeHardVetoReasons };
  }

  const singleIntersection = intersections.length === 1 ? intersections[0] : undefined;
  const summedOverlap = intersections.reduce((acc, item) => acc + item.overlapAreaM2, 0);

  let resolvedSite: number;
  let resolvedOverlap: number;
  let resolvedNet: number;
  let resolvedRatio: number;

  if (intersections.length > 1) {
    resolvedSite =
      initialSiteAreaM2 ?? Math.max(0, summedOverlap + (lastDifferenceNetM2 ?? 0));
    resolvedNet =
      lastDifferenceNetM2 ?? Math.max(0, resolvedSite - summedOverlap);
    resolvedOverlap =
      lastDifferenceNetM2 !== undefined
        ? Math.max(0, resolvedSite - resolvedNet)
        : Math.min(resolvedSite, summedOverlap);
    resolvedRatio =
      resolvedSite > 0 ? round2((resolvedOverlap / resolvedSite) * 100) : 0;
  } else {
    const rawOverlap = singleIntersection?.overlapAreaM2 ?? lastDeductedAreaM2;
    const rawNet = lastDifferenceNetM2 ?? singleIntersection?.netUsableAreaM2;
    resolvedSite =
      initialSiteAreaM2 ?? Math.max(0, (rawOverlap ?? 0) + (rawNet ?? 0));
    resolvedOverlap =
      rawOverlap ??
      (rawNet !== undefined ? Math.max(0, resolvedSite - rawNet) : 0);
    resolvedNet =
      rawNet ?? Math.max(0, resolvedSite - resolvedOverlap);
    resolvedRatio =
      singleIntersection?.overlapRatioPct ??
      (resolvedSite > 0 ? round2((resolvedOverlap / resolvedSite) * 100) : 0);
  }

  const constraintBreakdowns =
    intersections.length > 1
      ? intersections.map((item) => ({
          label: item.label,
          bufferDistanceM: item.bufferDistanceM,
          overlapAreaM2: round2(item.overlapAreaM2),
          overlapRatioPct:
            resolvedSite > 0 ? round2((item.overlapAreaM2 / resolvedSite) * 100) : item.overlapRatioPct,
          sourceEvidenceId: item.sourceEvidenceId,
          rigidity: item.rigidity,
        }))
      : undefined;

  // Authoritative backend rigidity_tier precedence on overlapping intersections
  const overlappingIntersections = intersections.filter(
    (item) => item.overlapAreaM2 > 0 || (intersections.length === 1 && explicitOverlapping === true)
  );
  let authoritativeConflictRigidity: ConstraintRigidity | undefined;
  if (overlappingIntersections.length > 0) {
    if (overlappingIntersections.some((item) => item.explicitRigidity === 'HARD_VETO')) {
      authoritativeConflictRigidity = 'HARD_VETO';
    } else if (overlappingIntersections.every((item) => item.explicitRigidity !== undefined)) {
      authoritativeConflictRigidity = overlappingIntersections.some(
        (item) => item.explicitRigidity === 'DEDUCTIBLE_SETBACK'
      )
        ? 'DEDUCTIBLE_SETBACK'
        : 'ADVISORY';
    }
  } else if (intersections.length === 0 && lastDifferenceRigidity) {
    authoritativeConflictRigidity = lastDifferenceRigidity;
  }

  return {
    metrics: {
      siteAreaM2: round2(resolvedSite),
      bufferDistanceM,
      bufferDistancesM: bufferDistancesM.length > 0 ? bufferDistancesM : undefined,
      overlapAreaM2: round2(resolvedOverlap),
      overlapRatioPct: round2(resolvedRatio),
      netUsableAreaM2: round2(resolvedNet),
      crsNote: 'PostGIS geography (WGS84 测地计算)',
      constraintBreakdowns,
    },
    explicitOverlapping,
    singleConstraintRigidity: singleIntersection?.rigidity,
    authoritativeConflictRigidity,
    authoritativeHardVetoReasons,
  };
};

const extractRules = (
  turn: AgentTurnViewModel | null | undefined,
  tools: AgentToolItem[],
  citations: Citation[],
  activeRegionName?: string | null,
  bufferDistanceM?: number,
  sourceEvidenceId?: string,
  bufferDistancesM: number[] = [],
  sourceEvidenceIds: string[] = [],
  bufferRecords: BufferRecord[] = []
): ComplianceRuleEvidence[] => {
  const rules: ComplianceRuleEvidence[] = [];
  const seenKeys = new Set<string>();

  const ruleTools = tools.filter((tool) => RULE_TOOLS.has(tool.toolName) && tool.status === 'succeeded');
  const docIdToEvidenceId = new Map<string, string>();
  const ruleToolEvidenceIds: string[] = [];
  for (const tool of ruleTools) {
    const output = asRecord(tool.output);
    if (!output) continue;
    const outputEvIds = Array.isArray(output.evidence_ids)
      ? output.evidence_ids
          .map((id) => asNonEmptyString(id))
          .filter((id): id is string => Boolean(id))
      : [];
    for (const id of outputEvIds) {
      if (!ruleToolEvidenceIds.includes(id)) ruleToolEvidenceIds.push(id);
    }
    const singleEvId = asNonEmptyString(output.evidence_id);
    if (singleEvId && !ruleToolEvidenceIds.includes(singleEvId)) {
      ruleToolEvidenceIds.push(singleEvId);
    }
    const listCandidates = [output.standards, output.items, output.documents, output.results].find(
      Array.isArray
    ) as Array<Record<string, unknown>> | undefined;
    if (listCandidates) {
      listCandidates.forEach((entry, idx) => {
        const rec = asRecord(entry);
        if (!rec) return;
        const docId = asNonEmptyString(rec.document_id) ?? asNonEmptyString(rec.id);
        const evId =
          asNonEmptyString(rec.evidence_id) ??
          asNonEmptyString(rec.evidenceId) ??
          outputEvIds[idx];
        if (docId && evId && !docIdToEvidenceId.has(docId)) {
          docIdToEvidenceId.set(docId, evId);
        }
        if (evId && !ruleToolEvidenceIds.includes(evId)) {
          ruleToolEvidenceIds.push(evId);
        }
      });
    }
  }

  const frozenEvidenceIds: string[] = [];
  if (turn?.items?.length) {
    for (const item of turn.items) {
      if (item.kind === 'evidence_frozen') {
        for (const id of (item as AgentEvidenceItem).evidenceIds) {
          const clean = asNonEmptyString(id);
          if (clean && !frozenEvidenceIds.includes(clean)) {
            frozenEvidenceIds.push(clean);
          }
        }
      }
    }
  }

  const claimedEvidenceIds = new Set<string>();
  const claimEvidenceId = (candidate?: string): string | undefined => {
    if (!candidate || claimedEvidenceIds.has(candidate)) return undefined;
    claimedEvidenceIds.add(candidate);
    return candidate;
  };

  citations.forEach((citation, index) => {
    const citRec = asRecord(citation);
    const title = (citation.title || '未命名规范条文').trim();
    const excerpt = (citation.excerpt || '').trim();
    const explicitCode =
      asNonEmptyString(citRec?.standard_code) ?? asNonEmptyString(citRec?.standardCode);
    const standardCode = explicitCode ?? extractStandardCode(`${title} ${excerpt}`);
    const isHardVetoRule = inferConstraintRigidity(`${title} ${excerpt}`) === 'HARD_VETO';
    const paramMeters = extractPreferredDistanceMeters(
      excerpt,
      bufferDistancesM,
      bufferDistanceM,
      !isHardVetoRule
    );
    const key = citation.document_id || `${title}:${index}`;
    if (seenKeys.has(key)) return;
    seenKeys.add(key);

    const directEvId =
      asNonEmptyString(citRec?.evidence_id) ?? asNonEmptyString(citRec?.evidenceId);
    const docMappedEvId = citation.document_id ? docIdToEvidenceId.get(citation.document_id) : undefined;
    const distanceMatchedBufferEvId =
      paramMeters !== undefined
        ? bufferRecords.find(
            (rec) =>
              rec.sourceEvidenceId &&
              !claimedEvidenceIds.has(rec.sourceEvidenceId) &&
              Math.abs(rec.distanceM - paramMeters) < 1e-6
          )?.sourceEvidenceId
        : undefined;

    let resolvedEvidenceId: string | undefined;
    if (directEvId) {
      resolvedEvidenceId = directEvId;
      claimedEvidenceIds.add(directEvId);
    } else if (docMappedEvId) {
      resolvedEvidenceId = docMappedEvId;
      claimedEvidenceIds.add(docMappedEvId);
    } else {
      resolvedEvidenceId =
        claimEvidenceId(distanceMatchedBufferEvId) ??
        (index === 0 ? claimEvidenceId(sourceEvidenceId) : undefined) ??
        claimEvidenceId(sourceEvidenceIds[index]) ??
        claimEvidenceId(ruleToolEvidenceIds[index]) ??
        claimEvidenceId(ruleToolEvidenceIds.find((id) => !claimedEvidenceIds.has(id))) ??
        (ruleToolEvidenceIds.length === 0 && sourceEvidenceIds.length === 0
          ? claimEvidenceId(frozenEvidenceIds[index])
          : undefined) ??
        `cit-${index + 1}`;
    }

    rules.push({
      evidenceId: resolvedEvidenceId,
      citationId: `cit-${index + 1}`,
      documentId: citation.document_id || undefined,
      standardCode,
      standardTitle: title,
      regionScope: inferRegionScope(title, excerpt, activeRegionName),
      clauseSummary: sanitizeClauseSummary(excerpt) || '已命中相关规划规范条款，点击查看完整原文。',
      parameterName: inferParameterName(title, excerpt),
      parameterValueM: Number.isFinite(paramMeters) ? paramMeters : undefined,
    });
  });

  if (rules.length > 0) {
    return rules;
  }

  // Fallback: extract from succeeded rule tools when citations have not been published yet
  for (const tool of ruleTools) {
    const output = asRecord(tool.output);
    if (!output) continue;

    const evidenceIds = Array.isArray(output.evidence_ids)
      ? output.evidence_ids
          .map((id) => asNonEmptyString(id))
          .filter((id): id is string => Boolean(id))
      : [];
    const singleEvId = asNonEmptyString(output.evidence_id);
    if (singleEvId && !evidenceIds.includes(singleEvId)) {
      evidenceIds.push(singleEvId);
    }
    const listCandidates = [output.standards, output.items, output.documents, output.results].find(
      Array.isArray
    ) as Array<Record<string, unknown>> | undefined;

    if (listCandidates && listCandidates.length > 0) {
      listCandidates.slice(0, 6).forEach((entry, idx) => {
        const rec = asRecord(entry);
        if (!rec) return;
        const title = String(rec.title ?? rec.standard_title ?? rec.name ?? '适用标准规范').trim();
        const excerpt = String(rec.excerpt ?? rec.summary ?? rec.clause_summary ?? '').trim();
        const docId = asNonEmptyString(rec.document_id) ?? asNonEmptyString(rec.id);
        const evId =
          asNonEmptyString(rec.evidence_id) ??
          asNonEmptyString(rec.evidenceId) ??
          evidenceIds[idx] ??
          (idx === 0 && sourceEvidenceId ? sourceEvidenceId : `cit-${rules.length + 1}`);
        const key = docId || evId;
        if (seenKeys.has(key)) return;
        seenKeys.add(key);

        const isHardVetoRule = inferConstraintRigidity(`${title} ${excerpt}`) === 'HARD_VETO';
        const paramMeters = extractPreferredDistanceMeters(
          excerpt,
          bufferDistancesM,
          bufferDistanceM,
          !isHardVetoRule
        );

        rules.push({
          evidenceId: evId,
          documentId: docId,
          standardCode:
            asNonEmptyString(rec.standard_code) ??
            asNonEmptyString(rec.standardCode) ??
            extractStandardCode(`${title} ${excerpt}`),
          standardTitle: title,
          regionScope:
            asNonEmptyString(rec.region_scope) ??
            inferRegionScope(title, excerpt, activeRegionName),
          clauseSummary: sanitizeClauseSummary(excerpt) || '已通过知识库召回适用规范依据。',
          parameterName: inferParameterName(title, excerpt),
          parameterValueM: Number.isFinite(paramMeters) ? paramMeters : undefined,
        });
      });
    } else if (evidenceIds.length > 0) {
      const queryText = String(asRecord(tool.arguments)?.query ?? '适用规划规范检索');
      evidenceIds.slice(0, 3).forEach((evId) => {
        if (seenKeys.has(evId)) return;
        seenKeys.add(evId);
        rules.push({
          evidenceId: evId,
          standardCode: extractStandardCode(queryText),
          standardTitle: queryText,
          regionScope: activeRegionName || '适用规范',
          clauseSummary: '已锁定规范证据快照，等待最终报告引用绑定。',
          parameterName: inferParameterName(queryText, ''),
          parameterValueM: bufferDistanceM,
        });
      });
    }
  }

  return rules;
};

const extractLayers = (
  tools: AgentToolItem[],
  userLayers: UserVectorLayerState[]
): ComplianceLayerBinding[] => {
  const bindings: ComplianceLayerBinding[] = [];
  const seenRefs = new Set<string>();
  const seenFallbackLabels = new Set<string>();

  const appendBinding = (params: {
    layerRef?: string;
    label: string;
    visible?: boolean;
    strokeColor?: string;
    featureCount?: number;
  }) => {
    const label = params.label.trim();
    if (!label) return;
    if (params.layerRef) {
      if (seenRefs.has(params.layerRef)) return;
      seenRefs.add(params.layerRef);
    } else if (seenFallbackLabels.has(label)) {
      return;
    }
    seenFallbackLabels.add(label);

    const role = classifyComplianceLayerRole(label);
    bindings.push({
      role,
      label,
      layerRef: params.layerRef,
      visible: params.visible ?? true,
      accentHex: params.strokeColor?.trim() || COMPLIANCE_LAYER_STYLES[role].stroke.color,
      featureCount: params.featureCount,
    });
  };

  for (const layer of userLayers) {
    appendBinding({
      layerRef: layer.layer_ref,
      label: layer.name,
      visible: layer.visible,
      strokeColor: layer.style?.stroke?.color,
      featureCount: layer.feature_count,
    });
  }

  // Supplement from succeeded render/import tools if not yet present in userLayers snapshot
  for (const tool of tools) {
    if (
      (tool.toolName !== 'render_geojson_layer' && tool.toolName !== 'import_vector_dataset') ||
      tool.status !== 'succeeded'
    ) {
      continue;
    }
    const output = asRecord(tool.output);
    const args = asRecord(tool.arguments);
    if (tool.toolName === 'render_geojson_layer') {
      if (Array.isArray(output?.layers)) {
        for (const rawItem of output.layers) {
          const item = asRecord(rawItem);
          if (!item) continue;
          const itemStyle = asRecord(item.style);
          const itemStroke = asRecord(itemStyle?.stroke);
          appendBinding({
            layerRef: typeof item.layer_ref === 'string' ? item.layer_ref : undefined,
            label: String(item.name ?? ''),
            visible: typeof item.visible === 'boolean' ? item.visible : true,
            strokeColor: typeof itemStroke?.color === 'string' ? itemStroke.color : undefined,
            featureCount: asFiniteNumber(item.feature_count),
          });
        }
        continue;
      }
      if (Array.isArray(args?.layers)) {
        const outputRefs = Array.isArray(output?.layer_refs) ? output.layer_refs : [];
        args.layers.forEach((rawItem, idx) => {
          const item = asRecord(rawItem);
          if (!item) return;
          const itemStyle = asRecord(item.style);
          const itemStroke = asRecord(itemStyle?.stroke);
          const fallbackRef = typeof outputRefs[idx] === 'string' ? outputRefs[idx] : undefined;
          appendBinding({
            layerRef: fallbackRef,
            label: String(item.name ?? ''),
            visible: true,
            strokeColor: typeof itemStroke?.color === 'string' ? itemStroke.color : undefined,
          });
        });
        continue;
      }
    }
    const outputStyle = asRecord(output?.style);
    const outputStroke = asRecord(outputStyle?.stroke);
    const argsStyle = asRecord(args?.style);
    const argsStroke = asRecord(argsStyle?.stroke);
    appendBinding({
      layerRef: typeof output?.layer_ref === 'string' ? output.layer_ref : undefined,
      label: String(output?.name ?? args?.name ?? ''),
      visible: typeof output?.visible === 'boolean' ? output.visible : true,
      strokeColor:
        (typeof outputStroke?.color === 'string' ? outputStroke.color : undefined) ??
        (typeof argsStroke?.color === 'string' ? argsStroke.color : undefined),
      featureCount: asFiniteNumber(output?.feature_count),
    });
  }

  return bindings;
};

export function hasComplianceAnalysisSignal(
  turn: AgentTurnViewModel | null | undefined,
  userLayers: UserVectorLayerState[] = []
): boolean {
  const tools = extractToolItems(turn);
  if (tools.some((tool) => COMPLIANCE_SIGNAL_TOOLS.has(tool.toolName))) {
    return true;
  }
  return userLayers.some((layer) => {
    const role = classifyComplianceLayerRole(layer.name);
    return role === 'buffer_zone' || role === 'overlap_conflict' || role === 'net_usable';
  });
}

export function projectComplianceReview({
  turn,
  citations = [],
  userLayers = [],
  activeRegionName,
  layersCleared = false,
  originalQuery,
}: ProjectComplianceReviewInput): ProjectedComplianceReviewModel {
  const tools = extractToolItems(turn);
  const steps = buildSteps(tools);
  const {
    bufferDistanceM,
    bufferDistancesM,
    bufferRecords,
    sourceEvidenceId,
    sourceEvidenceIds,
    hasFailedBuffer,
    boundaryBasisNote,
    boundaryBasisNotes,
  } = extractBufferInfo(tools);
  const {
    metrics: rawMetrics,
    explicitOverlapping,
    singleConstraintRigidity,
    authoritativeConflictRigidity,
    authoritativeHardVetoReasons,
  } = extractMetrics(tools, bufferDistanceM, bufferDistancesM, bufferRecords);
  const metrics: ProjectedComplianceSpatialMetrics | null = rawMetrics
    ? {
        ...rawMetrics,
        ...(boundaryBasisNote ? { boundaryBasisNote } : {}),
        ...(boundaryBasisNotes.length > 0 ? { boundaryBasisNotes } : {}),
      }
    : null;
  const rules = extractRules(
    turn,
    tools,
    citations,
    activeRegionName,
    bufferDistanceM,
    sourceEvidenceId,
    bufferDistancesM,
    sourceEvidenceIds,
    bufferRecords
  );
  const layers = layersCleared && userLayers.length === 0 ? [] : extractLayers(tools, userLayers);

  const hasActivity =
    tools.some(
      (tool) =>
        RULE_TOOLS.has(tool.toolName) ||
        BASELINE_TOOLS.has(tool.toolName) ||
        SPATIAL_TOOLS.has(tool.toolName) ||
        RENDER_TOOLS.has(tool.toolName)
    ) ||
    rules.length > 0 ||
    layers.length > 0;

  const missingEvidenceNotes: string[] = [];
  if (rules.length === 0) {
    missingEvidenceNotes.push('缺少规范条文依据（尚未召回适用标准或退距参数）。');
  }
  if (hasFailedBuffer) {
    missingEvidenceNotes.push('安全管控带生成失败或缺少有效的规范证据溯源 ID。');
  }
  if (!metrics) {
    missingEvidenceNotes.push('缺少 PostGIS 空间叠加面积核查结果。');
  }

  let verdict: ComplianceVerdict;
  let verdictReason: string;

  const isOverlapping =
    metrics !== null && (metrics.overlapAreaM2 > 0 || explicitOverlapping === true);

  if (metrics !== null && isOverlapping) {
    verdict = 'CONFLICT';
    verdictReason = `拟建地块与安全管控带存在压占冲突，压占面积 ${formatComplianceArea(metrics.overlapAreaM2)}（占比 ${metrics.overlapRatioPct.toFixed(2)}%）。`;
  } else if (metrics !== null && rules.length > 0 && !isOverlapping) {
    verdict = 'COMPLIANT';
    verdictReason = `拟建地块未压占安全管控带，合规净用地 ${formatComplianceArea(metrics.netUsableAreaM2)}，满足引用规范退距要求。`;
  } else {
    verdict = 'INSUFFICIENT_EVIDENCE';
    verdictReason = !hasActivity
      ? '尚未执行选址合规审查，请在对话区导入待审地块或发起合规核查指令。'
      : missingEvidenceNotes[0] || '当前证据尚不足以给出最终合规判定。';
  }

  const hardVetoReasons: string[] = [];
  let rigidityTier: ConstraintRigidity | undefined;

  if (verdict === 'CONFLICT') {
    if (authoritativeConflictRigidity) {
      // Backend spatial_overlay rigidity_tier is authoritative
      rigidityTier = authoritativeConflictRigidity;
      if (authoritativeConflictRigidity === 'HARD_VETO') {
        if (authoritativeHardVetoReasons.length > 0) {
          hardVetoReasons.push(...authoritativeHardVetoReasons);
        } else {
          hardVetoReasons.push(
            '涉及生态保护红线 / 永久基本农田 / 自然保护区核心区 / 行洪区 / 饮用水水源一级保护区等刚性禁建区压占，原则上不得仅靠扣减面积实施建设，须依法避让或开展法定调规论证。'
          );
        }
      }
    } else {
      const hasMultiBreakdown = Boolean(
        metrics?.constraintBreakdowns && metrics.constraintBreakdowns.length > 0
      );
      const vetoBreakdown = metrics?.constraintBreakdowns?.some(
        (item) => item.overlapAreaM2 > 0 && item.rigidity === 'HARD_VETO'
      );
      const vetoConflictLayer = layers.some(
        (layer) =>
          layer.role === 'overlap_conflict' &&
          (layer.featureCount === undefined || layer.featureCount > 0) &&
          inferConstraintRigidity(layer.label) === 'HARD_VETO'
      );
      const singleConstraintVeto =
        !hasMultiBreakdown &&
        (singleConstraintRigidity === 'HARD_VETO' ||
          (rules.length > 0 &&
            rules.every(
              (rule) =>
                inferConstraintRigidity(`${rule.standardTitle} ${rule.parameterName}`) ===
                'HARD_VETO'
            )));
      if (vetoBreakdown || vetoConflictLayer || singleConstraintVeto) {
        hardVetoReasons.push(
          '涉及生态保护红线 / 永久基本农田 / 自然保护区核心区 / 行洪区 / 饮用水水源一级保护区等刚性禁建区压占，原则上不得仅靠扣减面积实施建设，须依法避让或开展法定调规论证。'
        );
        rigidityTier = 'HARD_VETO';
      } else {
        rigidityTier = 'DEDUCTIBLE_SETBACK';
      }
    }
  }

  const resolvedOriginalQuery =
    asNonEmptyString(originalQuery) ??
    asNonEmptyString(asRecord(turn)?.originalQuery) ??
    asNonEmptyString(asRecord(turn)?.userQuery);

  return {
    turnId: turn?.turnId ?? 'idle',
    verdict,
    verdictReason,
    rigidityTier,
    hardVetoReasons: hardVetoReasons.length > 0 ? hardVetoReasons : undefined,
    activeRegionName: activeRegionName || undefined,
    originalQuery: resolvedOriginalQuery,
    hasActivity,
    steps,
    rules,
    metrics,
    layers,
    missingEvidenceNotes,
  };
}
