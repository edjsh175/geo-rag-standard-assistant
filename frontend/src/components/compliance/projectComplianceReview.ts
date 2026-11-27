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
} from './types';

export interface ProjectComplianceReviewInput {
  turn: AgentTurnViewModel | null | undefined;
  citations?: Citation[];
  userLayers?: UserVectorLayerState[];
  activeRegionName?: string | null;
}

const RULE_TOOLS = new Set([
  'retrieve_kb',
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
const DISTANCE_METERS_REGEX = /(\d+(?:\.\d+)?)\s*(?:米|m\b)/i;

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
    // Strip HTML tags such as <table><tr><td ...> from MinerU OCR excerpts
    .replace(/<[^>]+>/g, ' ')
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

const inferRegionScope = (title: string, excerpt: string, activeRegionName?: string | null): string => {
  const combined = `${title} ${excerpt}`;
  if (/DB51|四川/i.test(combined)) return '四川省 (DB51)';
  if (/GB(?:\/T)?\b|国家标准|公路安全保护条例|国务院/i.test(combined)) return '全国 (GB/法规)';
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

const extractBufferInfo = (tools: AgentToolItem[]) => {
  const bufferTools = tools.filter((tool) => tool.toolName === 'create_buffer');
  let bufferDistanceM: number | undefined;
  let sourceEvidenceId: string | undefined;
  let hasFailedBuffer = false;

  for (const tool of bufferTools) {
    if (tool.status === 'failed') {
      hasFailedBuffer = true;
      continue;
    }
    const output = asRecord(tool.output);
    const args = asRecord(tool.arguments);
    const dist =
      asFiniteNumber(output?.distance_m) ??
      asFiniteNumber(output?.distance) ??
      asFiniteNumber(args?.distance_m) ??
      asFiniteNumber(args?.distance);
    if (dist !== undefined && dist > 0) {
      bufferDistanceM = dist;
    }
    const evId =
      (typeof output?.source_evidence_id === 'string' && output.source_evidence_id.trim()) ||
      (typeof args?.source_evidence_id === 'string' && args.source_evidence_id.trim()) ||
      undefined;
    if (evId) {
      sourceEvidenceId = evId;
    }
  }

  return { bufferDistanceM, sourceEvidenceId, hasFailedBuffer };
};

const extractMetrics = (
  tools: AgentToolItem[],
  bufferDistanceM?: number
): { metrics: ComplianceSpatialMetrics | null; explicitOverlapping?: boolean } => {
  const overlayTools = tools.filter(
    (tool) => tool.toolName === 'spatial_overlay' && tool.status === 'succeeded'
  );
  if (overlayTools.length === 0) {
    return { metrics: null };
  }

  let siteAreaM2: number | undefined;
  let overlapAreaM2: number | undefined;
  let overlapRatioPct: number | undefined;
  let netUsableAreaM2: number | undefined;
  let explicitOverlapping: boolean | undefined;

  for (const tool of overlayTools) {
    const args = asRecord(tool.arguments);
    const rawOutput = asRecord(tool.output);
    const output = asRecord(rawOutput?.result) ?? rawOutput;
    if (!output) continue;

    const operation = String(output.operation ?? args?.operation ?? '').toLowerCase();
    const leftArea = asFiniteNumber(output.left_area_m2) ?? asFiniteNumber(output.site_area_m2);
    if (leftArea !== undefined && leftArea >= 0) {
      siteAreaM2 = leftArea;
    }

    if (typeof output.is_overlapping === 'boolean') {
      explicitOverlapping = output.is_overlapping;
    }

    if (operation === 'intersection' || output.overlap_area_m2 !== undefined) {
      const overlap = asFiniteNumber(output.overlap_area_m2) ?? asFiniteNumber(output.area_m2);
      if (overlap !== undefined && overlap >= 0) {
        overlapAreaM2 = overlap;
      }
      const ratio = asFiniteNumber(output.overlap_ratio_pct);
      if (ratio !== undefined && ratio >= 0) {
        overlapRatioPct = ratio;
      }
      const net = asFiniteNumber(output.net_usable_area_m2);
      if (net !== undefined && net >= 0 && netUsableAreaM2 === undefined) {
        netUsableAreaM2 = net;
      }
    } else if (operation === 'difference') {
      const net = asFiniteNumber(output.net_usable_area_m2) ?? asFiniteNumber(output.area_m2);
      if (net !== undefined && net >= 0) {
        netUsableAreaM2 = net;
      }
      const deducted = asFiniteNumber(output.deducted_area_m2);
      if (deducted !== undefined && deducted >= 0 && overlapAreaM2 === undefined) {
        overlapAreaM2 = deducted;
      }
    }
  }

  if (siteAreaM2 === undefined && overlapAreaM2 === undefined && netUsableAreaM2 === undefined) {
    return { metrics: null, explicitOverlapping };
  }

  const resolvedSite = siteAreaM2 ?? Math.max(0, (overlapAreaM2 ?? 0) + (netUsableAreaM2 ?? 0));
  const resolvedOverlap =
    overlapAreaM2 ??
    (netUsableAreaM2 !== undefined ? Math.max(0, resolvedSite - netUsableAreaM2) : 0);
  const resolvedNet =
    netUsableAreaM2 ?? Math.max(0, resolvedSite - resolvedOverlap);
  const resolvedRatio =
    overlapRatioPct ??
    (resolvedSite > 0 ? round2((resolvedOverlap / resolvedSite) * 100) : 0);

  return {
    metrics: {
      siteAreaM2: round2(resolvedSite),
      bufferDistanceM,
      overlapAreaM2: round2(resolvedOverlap),
      overlapRatioPct: round2(resolvedRatio),
      netUsableAreaM2: round2(resolvedNet),
      crsNote: 'PostGIS geography (WGS84 测地计算)',
    },
    explicitOverlapping,
  };
};

const extractRules = (
  tools: AgentToolItem[],
  citations: Citation[],
  activeRegionName?: string | null,
  bufferDistanceM?: number,
  sourceEvidenceId?: string
): ComplianceRuleEvidence[] => {
  const rules: ComplianceRuleEvidence[] = [];
  const seenKeys = new Set<string>();

  citations.forEach((citation, index) => {
    const title = (citation.title || '未命名规范条文').trim();
    const excerpt = (citation.excerpt || '').trim();
    const codeMatch = `${title} ${excerpt}`.match(STANDARD_CODE_REGEX);
    const distMatch = excerpt.match(DISTANCE_METERS_REGEX);
    const paramMeters = distMatch ? Number(distMatch[1]) : bufferDistanceM;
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
        const distMatch = excerpt.match(DISTANCE_METERS_REGEX);
        const paramMeters = distMatch ? Number(distMatch[1]) : bufferDistanceM;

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
  const seenLabels = new Set<string>();

  for (const layer of userLayers) {
    const role = classifyComplianceLayerRole(layer.name);
    seenRefs.add(layer.layer_ref);
    seenLabels.add(layer.name);
    bindings.push({
      role,
      label: layer.name,
      layerRef: layer.layer_ref,
      visible: layer.visible,
      accentHex: layer.style?.stroke?.color || COMPLIANCE_LAYER_STYLES[role].stroke.color,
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
    const layerRef = typeof output?.layer_ref === 'string' ? output.layer_ref : undefined;
    const label = String(output?.name ?? args?.name ?? '').trim();
    if (!label) continue;
    if ((layerRef && seenRefs.has(layerRef)) || seenLabels.has(label)) continue;
    if (layerRef) seenRefs.add(layerRef);
    seenLabels.add(label);

    const role = classifyComplianceLayerRole(label);
    bindings.push({
      role,
      label,
      layerRef,
      visible: typeof output?.visible === 'boolean' ? output.visible : true,
      accentHex: COMPLIANCE_LAYER_STYLES[role].stroke.color,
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
}: ProjectComplianceReviewInput): ComplianceReviewPanelModel {
  const tools = extractToolItems(turn);
  const steps = buildSteps(tools);
  const { bufferDistanceM, sourceEvidenceId, hasFailedBuffer } = extractBufferInfo(tools);
  const { metrics, explicitOverlapping } = extractMetrics(tools, bufferDistanceM);
  const rules = extractRules(tools, citations, activeRegionName, bufferDistanceM, sourceEvidenceId);
  const layers = extractLayers(tools, userLayers);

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

  return {
    turnId: turn?.turnId ?? 'idle',
    verdict,
    verdictReason,
    activeRegionName: activeRegionName || undefined,
    hasActivity,
    steps,
    rules,
    metrics,
    layers,
    missingEvidenceNotes,
  };
}
