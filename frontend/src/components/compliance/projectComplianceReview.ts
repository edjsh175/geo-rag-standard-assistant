import type { Citation } from '../../types';
import type { UserVectorLayerState } from '../../gis/contracts';
import {
  classifyComplianceLayerRole,
  COMPLIANCE_LAYER_STYLES,
} from '../../gis/complianceLayerPresets';
import type { AgentToolItem, AgentTurnViewModel } from '../agent/types';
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

const STANDARD_CODE_REGEX = /(?:GB|DB\d+|CJJ|JTG|SL|TD|HJ|DL)(?:\/T)?\s*[\d.-]+(?:-\d{4})?/i;
const DISTANCE_METERS_REGEX = /(\d+(?:\.\d+)?)\s*(?:米|m\b)/gi;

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
  if (/GB(?:\/T)?\b|GWY|国家标准|公路安全保护条例|铁路安全管理条例|国务院|全国/i.test(combined)) {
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

export const inferConstraintRigidity = (text: string): ConstraintRigidity => {
  if (/生态保护红线|生态红线|永久基本农田|饮用水源一级|一级保护区|禁建区|DEMO-ECO/i.test(text)) {
    return 'HARD_VETO';
  }
  if (/公路|高速|铁路|河道|管控带|缓冲|退距|建筑控制区|安全保护区/i.test(text)) {
    return 'DEDUCTIBLE_SETBACK';
  }
  return 'ADVISORY';
};

const extractBufferInfo = (tools: AgentToolItem[]) => {
  const bufferTools = tools.filter((tool) => tool.toolName === 'create_buffer');
  const bufferDistancesM: number[] = [];
  const sourceEvidenceIds: string[] = [];
  let hasFailedBuffer = false;
  let boundaryBasisNote: string | undefined;

  for (const tool of bufferTools) {
    if (tool.status === 'failed') {
      hasFailedBuffer = true;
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
    if (dist !== undefined && dist > 0 && !bufferDistancesM.includes(dist)) {
      bufferDistancesM.push(dist);
    }
    const halfWidth = asFiniteNumber(output?.half_width_m) ?? asFiniteNumber(args?.half_width_m);
    const effDist = asFiniteNumber(output?.effective_distance_m);
    if (halfWidth !== undefined && halfWidth > 0 && !boundaryBasisNote) {
      const total = effDist ?? (dist !== undefined ? dist + halfWidth : halfWidth);
      boundaryBasisNote = `几何基准：含中心线半幅修正 +${halfWidth} m（实际缓冲半径 ${total} m）`;
    }
    const evId =
      (typeof output?.source_evidence_id === 'string' && output.source_evidence_id.trim()) ||
      (typeof args?.source_evidence_id === 'string' && args.source_evidence_id.trim()) ||
      undefined;
    if (evId && !sourceEvidenceIds.includes(evId)) {
      sourceEvidenceIds.push(evId);
    }
  }

  return {
    bufferDistanceM: bufferDistancesM[0],
    bufferDistancesM,
    sourceEvidenceId: sourceEvidenceIds[0],
    sourceEvidenceIds,
    hasFailedBuffer,
    boundaryBasisNote,
  };
};

const inferConstraintLabel = (
  tool: AgentToolItem,
  index: number,
  bufferDistancesM: number[]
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
  if (bufferDistancesM[index] !== undefined) {
    return `约束 ${index + 1} (${bufferDistancesM[index]}m 管控带)`;
  }
  return `空间管控约束 ${index + 1}`;
};

const extractMetrics = (
  tools: AgentToolItem[],
  bufferDistanceM?: number,
  bufferDistancesM: number[] = []
): {
  metrics: ComplianceSpatialMetrics | null;
  explicitOverlapping?: boolean;
  singleConstraintRigidity?: ConstraintRigidity;
} => {
  const overlayTools = tools.filter(
    (tool) => tool.toolName === 'spatial_overlay' && tool.status === 'succeeded'
  );
  if (overlayTools.length === 0) {
    return { metrics: null };
  }

  let initialSiteAreaM2: number | undefined;
  let lastDifferenceNetM2: number | undefined;
  let lastDeductedAreaM2: number | undefined;
  let explicitOverlapping: boolean | undefined;
  const intersections: Array<{
    label: string;
    overlapAreaM2: number;
    overlapRatioPct?: number;
    netUsableAreaM2?: number;
    bufferDistanceM?: number;
  }> = [];

  for (const tool of overlayTools) {
    const args = asRecord(tool.arguments);
    const rawOutput = asRecord(tool.output);
    const output = asRecord(rawOutput?.result) ?? rawOutput;
    if (!output) continue;

    const operation = String(output.operation ?? args?.operation ?? '').toLowerCase();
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
        intersections.push({
          label: inferConstraintLabel(tool, idx, bufferDistancesM),
          overlapAreaM2: overlap,
          overlapRatioPct: ratio,
          netUsableAreaM2: net,
          bufferDistanceM: bufferDistancesM[idx],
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
    }
  }

  if (
    initialSiteAreaM2 === undefined &&
    intersections.length === 0 &&
    lastDifferenceNetM2 === undefined
  ) {
    return { metrics: null, explicitOverlapping };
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
          rigidity: inferConstraintRigidity(item.label),
        }))
      : undefined;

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
    singleConstraintRigidity: singleIntersection
      ? inferConstraintRigidity(singleIntersection.label)
      : undefined,
  };
};

const extractRules = (
  tools: AgentToolItem[],
  citations: Citation[],
  activeRegionName?: string | null,
  bufferDistanceM?: number,
  sourceEvidenceId?: string,
  bufferDistancesM: number[] = []
): ComplianceRuleEvidence[] => {
  const rules: ComplianceRuleEvidence[] = [];
  const seenKeys = new Set<string>();

  citations.forEach((citation, index) => {
    const title = (citation.title || '未命名规范条文').trim();
    const excerpt = (citation.excerpt || '').trim();
    const codeMatch = `${title} ${excerpt}`.match(STANDARD_CODE_REGEX);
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

    rules.push({
      evidenceId: index === 0 && sourceEvidenceId ? sourceEvidenceId : `cit-${index + 1}`,
      citationId: `cit-${index + 1}`,
      documentId: citation.document_id || undefined,
      standardCode: codeMatch ? codeMatch[0].trim() : undefined,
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
  const ruleTools = tools.filter((tool) => RULE_TOOLS.has(tool.toolName) && tool.status === 'succeeded');
  for (const tool of ruleTools) {
    const output = asRecord(tool.output);
    if (!output) continue;

    const evidenceIds = Array.isArray(output.evidence_ids)
      ? output.evidence_ids.filter((id): id is string => typeof id === 'string' && id.trim().length > 0)
      : [];
    const listCandidates = [output.standards, output.items, output.documents, output.results].find(
      Array.isArray
    ) as Array<Record<string, unknown>> | undefined;

    if (listCandidates && listCandidates.length > 0) {
      listCandidates.slice(0, 6).forEach((entry, idx) => {
        const rec = asRecord(entry);
        if (!rec) return;
        const title = String(rec.title ?? rec.standard_title ?? rec.name ?? '适用标准规范').trim();
        const excerpt = String(rec.excerpt ?? rec.summary ?? rec.clause_summary ?? '').trim();
        const docId = typeof rec.document_id === 'string' ? rec.document_id : typeof rec.id === 'string' ? rec.id : undefined;
        const evId =
          (typeof rec.evidence_id === 'string' && rec.evidence_id) ||
          evidenceIds[idx] ||
          (idx === 0 && sourceEvidenceId ? sourceEvidenceId : `${tool.callId}-${idx + 1}`);
        const key = docId || evId;
        if (seenKeys.has(key)) return;
        seenKeys.add(key);

        const codeMatch = `${title} ${excerpt}`.match(STANDARD_CODE_REGEX);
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
            typeof rec.standard_code === 'string'
              ? rec.standard_code
              : codeMatch
                ? codeMatch[0].trim()
                : undefined,
          standardTitle: title,
          regionScope:
            typeof rec.region_scope === 'string'
              ? rec.region_scope
              : inferRegionScope(title, excerpt, activeRegionName),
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
}: ProjectComplianceReviewInput): ComplianceReviewPanelModel {
  const tools = extractToolItems(turn);
  const steps = buildSteps(tools);
  const { bufferDistanceM, bufferDistancesM, sourceEvidenceId, hasFailedBuffer, boundaryBasisNote } =
    extractBufferInfo(tools);
  const { metrics: rawMetrics, explicitOverlapping, singleConstraintRigidity } = extractMetrics(
    tools,
    bufferDistanceM,
    bufferDistancesM
  );
  const metrics = rawMetrics
    ? {
        ...rawMetrics,
        ...(boundaryBasisNote ? { boundaryBasisNote } : {}),
      }
    : null;
  const rules = extractRules(
    tools,
    citations,
    activeRegionName,
    bufferDistanceM,
    sourceEvidenceId,
    bufferDistancesM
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
  if (verdict === 'CONFLICT') {
    const hasMultiBreakdown = Boolean(metrics?.constraintBreakdowns && metrics.constraintBreakdowns.length > 0);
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
            (rule) => inferConstraintRigidity(`${rule.standardTitle} ${rule.parameterName}`) === 'HARD_VETO'
          )));
    if (vetoBreakdown || vetoConflictLayer || singleConstraintVeto) {
      hardVetoReasons.push('涉及生态保护红线 / 永久基本农田等刚性禁建区压占，原则上不得仅靠扣减面积实施建设，须依法避让或开展法定调规论证。');
    }
  }
  const rigidityTier: ConstraintRigidity | undefined =
    verdict === 'CONFLICT'
      ? hardVetoReasons.length > 0
        ? 'HARD_VETO'
        : 'DEDUCTIBLE_SETBACK'
      : undefined;

  return {
    turnId: turn?.turnId ?? 'idle',
    verdict,
    verdictReason,
    rigidityTier,
    hardVetoReasons: hardVetoReasons.length > 0 ? hardVetoReasons : undefined,
    activeRegionName: activeRegionName || undefined,
    hasActivity,
    steps,
    rules,
    metrics,
    layers,
    missingEvidenceNotes,
  };
}
