import React from 'react';
import {
  ShieldCheck,
  AlertTriangle,
  HelpCircle,
  CheckCircle2,
  Circle,
  Loader2,
  XCircle,
  BookOpen,
  Layers,
  Crosshair,
  Eye,
  EyeOff,
  PanelRightClose,
  ArrowRight,
  Ruler,
  FileDown,
  MapPin,
  X,
} from 'lucide-react';
import { cn } from '../../lib/utils';
import { glassLightStyle, glassStyle } from '../../lib/glass';
import { exportBrowserUserLayersGeoJson, getBrowserMapContext } from '../../gis/browserBridge';
import { buildComplianceReportMarkdown, downloadTextFile } from './exportComplianceReport';
import { formatComplianceArea } from './projectComplianceReview';
import type {
  ComplianceReviewPanelModel,
  ComplianceStepState,
  ComplianceVerdict,
} from './types';

export const EXAMPLE_COMPLIANCE_PROMPT =
  '请核查双流区拟建地块与高速公路安全退距管控带的压占情况，并分层渲染安全管控带、压占冲突区与扣减后合规净用地';

export interface ComplianceResultPanelProps {
  model: ComplianceReviewPanelModel;
  onClose?: () => void;
  onCitationClick?: (documentId: string) => void | Promise<void>;
  onToggleLayerVisibility?: (layerRef: string, visible: boolean) => void | Promise<void>;
  onFitLayer?: (layerRef: string) => void | Promise<void>;
  onFillExamplePrompt?: (prompt: string) => void;
  className?: string;
}

const VERDICT_CONFIG: Record<
  ComplianceVerdict,
  {
    label: string;
    badgeClass: string;
    icon: React.ComponentType<{ className?: string }>;
  }
> = {
  COMPLIANT: {
    label: '合规通过',
    badgeClass: 'bg-emerald-500/12 border-emerald-500/30 text-emerald-600 dark:text-emerald-400',
    icon: ShieldCheck,
  },
  CONFLICT: {
    label: '存在压占冲突',
    badgeClass: 'bg-red-500/12 border-red-500/30 text-red-600 dark:text-red-400',
    icon: AlertTriangle,
  },
  INSUFFICIENT_EVIDENCE: {
    label: '证据不足',
    badgeClass: 'bg-amber-500/12 border-amber-500/30 text-amber-600 dark:text-amber-400',
    icon: HelpCircle,
  },
};

const renderStepIcon = (status: ComplianceStepState) => {
  switch (status) {
    case 'completed':
      return <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" strokeWidth={1.5} />;
    case 'running':
      return <Loader2 className="w-4 h-4 text-primary-container animate-spin shrink-0" strokeWidth={1.5} />;
    case 'failed':
      return <XCircle className="w-4 h-4 text-red-500 shrink-0" strokeWidth={1.5} />;
    default:
      return <Circle className="w-4 h-4 text-on-background/30 shrink-0" strokeWidth={1.5} />;
  }
};

export type GeoJsonExportAttemptResult =
  | { ok: true; featureCollection: Record<string, unknown>; featureCount: number }
  | { ok: false; notice: string };

export const resolveGeoJsonExportAttempt = (
  exportableLayerRefs: string[],
  totalModelLayerCount: number,
  getMapContext = getBrowserMapContext,
  exportLayers = exportBrowserUserLayersGeoJson,
): GeoJsonExportAttemptResult => {
  const mapContext = getMapContext();
  if (mapContext?.dimension === '3d') {
    return {
      ok: false,
      notice: '当前为 3D 地球模式，暂不支持导出 GeoJSON，请切换至 2D 地图模式后再导出。',
    };
  }
  if (exportableLayerRefs.length === 0) {
    return {
      ok: false,
      notice:
        totalModelLayerCount > 0
          ? '当前审查图层来自历史记录，尚未加载到 2D 地图画布，请重新渲染后再导出 GeoJSON。'
          : '当前没有可导出的审查矢量图层。',
    };
  }
  const fc = exportLayers(exportableLayerRefs);
  if (!fc) {
    return {
      ok: false,
      notice: '当前地图视图暂不支持导出 GeoJSON，请确认已切换到 2D 地图模式并等待图层就绪。',
    };
  }
  const features = Array.isArray((fc as { features?: unknown[] }).features)
    ? (fc as { features: unknown[] }).features
    : [];
  if (features.length === 0) {
    return {
      ok: false,
      notice: '未找到可导出的矢量要素，请确认 2D 审查图层已加载。',
    };
  }
  return { ok: true, featureCollection: fc, featureCount: features.length };
};

export const ComplianceResultPanel: React.FC<ComplianceResultPanelProps> = ({
  model,
  onClose,
  onCitationClick,
  onToggleLayerVisibility,
  onFitLayer,
  onFillExamplePrompt,
  className,
}) => {
  const verdictMeta = VERDICT_CONFIG[model.verdict];
  const VerdictIcon = verdictMeta.icon;
  const [exportNotice, setExportNotice] = React.useState<{
    tone: 'warning' | 'success';
    message: string;
  } | null>(null);

  React.useEffect(() => {
    setExportNotice(null);
  }, [model.turnId]);

  React.useEffect(() => {
    if (!exportNotice) return;
    const timer = window.setTimeout(() => setExportNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [exportNotice]);

  const exportableLayerRefs = model.layers
    .map((item) => item.layerRef)
    .filter((ref): ref is string => Boolean(ref));

  const handleExportReport = () => {
    const markdown = buildComplianceReportMarkdown(model);
    const regionPart =
      (model.activeRegionName || '').replace(/[^\u4e00-\u9fa5a-zA-Z0-9_-]/g, '') || '选址';
    const stamp = new Date().toISOString().slice(0, 10);
    downloadTextFile(markdown, `合规预审报告_${regionPart}_${stamp}.md`, 'text/markdown;charset=utf-8');
  };

  const handleExportGeoJson = () => {
    const attempt = resolveGeoJsonExportAttempt(exportableLayerRefs, model.layers.length);
    if ('notice' in attempt) {
      setExportNotice({ tone: 'warning', message: attempt.notice });
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10);
    downloadTextFile(
      JSON.stringify(attempt.featureCollection, null, 2),
      `合规审查成果图层_${stamp}.geojson`,
      'application/geo+json;charset=utf-8',
    );
    setExportNotice({
      tone: 'success',
      message: `已导出 ${attempt.featureCount} 个审查矢量要素（GeoJSON）。`,
    });
  };

  return (
    <aside
      aria-label="合规审查结果面板"
      className={cn(
        'h-full flex flex-col rounded-2xl overflow-hidden glass border border-outline',
        className
      )}
      style={glassStyle}
    >
      {/* Header */}
      <div
        className="px-4 py-3 flex items-center justify-between shrink-0 glass-light border-b border-outline"
        style={glassLightStyle}
      >
        <div className="flex items-center gap-3 min-w-0">
          <div className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 bg-surface-container border border-outline">
            <ShieldCheck className="w-4 h-4 text-primary-container" strokeWidth={1.5} />
          </div>
          <div className="min-w-0">
            <h2 className="text-sm font-medium font-headline text-on-background truncate">
              合规审查结果
            </h2>
            <p className="text-xs text-on-background/55 truncate">
              {model.activeRegionName ? `${model.activeRegionName} · 双证据协同视图` : '规范溯源 · 空间压占核查'}
            </p>
          </div>
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="收起合规审查结果面板"
            title="收起合规审查结果面板"
            className="w-8 h-8 rounded-lg flex items-center justify-center transition-colors bg-on-background/5 hover:bg-on-background/10 border border-outline cursor-pointer"
          >
            <PanelRightClose className="w-4 h-4 text-on-background/60" strokeWidth={1.5} />
          </button>
        )}
      </div>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar p-4 space-y-4">
        {/* 4-Step Progress Strip */}
        <section aria-label="审查进度" className="rounded-xl p-3 bg-surface-container-low/70 border border-outline">
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs font-medium text-on-background/60">
              审查流程进度
            </span>
            <span className="text-xs font-mono tabular-nums text-on-background/45">
              {model.steps.filter((s) => s.status === 'completed').length}/{model.steps.length}
            </span>
          </div>
          <div className="grid grid-cols-4 gap-2">
            {model.steps.map((step) => (
              <div
                key={step.key}
                data-step-key={step.key}
                data-step-status={step.status}
                className={cn(
                  'rounded-lg px-2 py-2 flex flex-col items-center justify-center gap-1 border text-center transition-colors',
                  step.status === 'completed'
                    ? 'bg-emerald-500/8 border-emerald-500/20'
                    : step.status === 'running'
                      ? 'bg-primary-container/10 border-primary-container/30'
                      : step.status === 'failed'
                        ? 'bg-red-500/8 border-red-500/25'
                        : 'bg-on-background/[0.03] border-outline'
                )}
              >
                {renderStepIcon(step.status)}
                <span className="text-xs font-medium text-on-background/85 leading-tight">
                  {step.label}
                </span>
              </div>
            ))}
          </div>
        </section>

        {!model.hasActivity ? (
          /* Empty State */
          <section
            data-testid="compliance-empty-state"
            className="rounded-xl p-4 bg-surface-container-low/70 border border-outline space-y-3"
          >
            <div className="flex items-center gap-2 text-on-background/90">
              <ShieldCheck className="w-4 h-4 text-primary-container shrink-0" strokeWidth={1.5} />
              <span className="text-xs font-medium">准备开展建设项目选址合规审查</span>
            </div>
            <p className="text-xs leading-relaxed text-on-background/60">
              在右侧对话区通过附件按钮导入拟建地块（GeoJSON / Shapefile）并输入核查指令，系统将自动串联「查规范 → 查底图 → PostGIS 退距与压占计算 → 黄/红/绿分层渲染」并在此同步呈现双证据报告。
            </p>
            {onFillExamplePrompt && (
              <button
                type="button"
                onClick={() => onFillExamplePrompt(EXAMPLE_COMPLIANCE_PROMPT)}
                className="w-full px-3 py-2 rounded-lg text-xs font-medium transition-colors cursor-pointer flex items-center justify-center gap-1.5 border border-primary-container/35 bg-primary-container/12 text-primary-container hover:bg-primary-container/20"
              >
                <span>填入示例：双流区高速退距核查</span>
                <ArrowRight className="w-4 h-4" strokeWidth={1.5} />
              </button>
            )}
          </section>
        ) : (
          <>
            {/* Verdict Badge Card */}
            <section
              data-verdict={model.verdict}
              className="rounded-xl p-4 bg-surface-container-low/70 border border-outline space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-on-background/60">
                  合规判定结论
                </span>
                <span
                  className={cn(
                    'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-md text-xs font-medium border',
                    verdictMeta.badgeClass
                  )}
                >
                  <VerdictIcon className="w-3.5 h-3.5" />
                  {verdictMeta.label}
                </span>
              </div>
              <p className="text-xs leading-relaxed text-on-background/85">{model.verdictReason}</p>
              {model.verdict === 'CONFLICT' && model.rigidityTier === 'HARD_VETO' && (
                <div
                  data-rigidity-tier="HARD_VETO"
                  className="mt-2 rounded-lg px-2.5 py-2 bg-red-600/12 border border-red-600/35 space-y-1"
                >
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-red-700 dark:text-red-300">
                    <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                    <span>触发刚性禁建否决（一票否决类管控区）</span>
                  </div>
                  {model.hardVetoReasons?.map((reason, idx) => (
                    <p key={idx} className="text-xs leading-relaxed text-red-700/90 dark:text-red-300/90">
                      {reason}
                    </p>
                  ))}
                </div>
              )}
              {model.verdict === 'INSUFFICIENT_EVIDENCE' && model.missingEvidenceNotes.length > 0 && (
                <ul className="pt-1 space-y-1 border-t border-outline/60">
                  {model.missingEvidenceNotes.map((note, idx) => (
                    <li key={idx} className="text-xs text-amber-600 dark:text-amber-400/90 leading-relaxed">
                      · {note}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {/* Spatial Metrics Table */}
            <section className="rounded-xl p-4 bg-surface-container-low/70 border border-outline space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Ruler className="w-4 h-4 text-on-background/55" strokeWidth={1.5} />
                  <span className="text-xs font-medium text-on-background/60">
                    空间量化指标
                  </span>
                </div>
                {model.metrics && (
                  <span className="text-xs font-mono text-on-background/45">WGS84</span>
                )}
              </div>

              {model.metrics ? (
                <div className="space-y-2">
                  <div className="grid grid-cols-2 gap-2">
                    <div className="rounded-lg p-3 bg-on-background/[0.03] border border-outline">
                      <div className="text-xs text-on-background/55">原始地块面积</div>
                      <div className="text-sm font-medium font-mono tabular-nums text-on-background mt-1">
                        {formatComplianceArea(model.metrics.siteAreaM2)}
                      </div>
                    </div>
                    <div className="rounded-lg p-3 bg-on-background/[0.03] border border-outline">
                      <div className="text-xs text-on-background/55">安全缓冲距</div>
                      <div className="text-sm font-medium font-mono tabular-nums text-on-background mt-1">
                        {model.metrics.bufferDistancesM && model.metrics.bufferDistancesM.length > 1
                          ? model.metrics.bufferDistancesM.map((d) => `${d} m`).join(' / ')
                          : model.metrics.bufferDistanceM !== undefined
                            ? `${model.metrics.bufferDistanceM} m`
                            : '—'}
                      </div>
                    </div>
                    <div className="rounded-lg p-3 bg-red-500/8 border border-red-500/20">
                      <div className="text-xs text-red-600/80 dark:text-red-400/85">压占冲突面积</div>
                      <div className="text-sm font-medium font-mono tabular-nums text-red-600 dark:text-red-400 mt-1">
                        {formatComplianceArea(model.metrics.overlapAreaM2)}
                      </div>
                      <div className="text-xs font-mono tabular-nums text-red-600/75 dark:text-red-400/80 mt-0.5">
                        占比 {model.metrics.overlapRatioPct.toFixed(2)}%
                      </div>
                    </div>
                    <div className="rounded-lg p-3 bg-emerald-500/8 border border-emerald-500/20">
                      <div className="text-xs text-emerald-600/80 dark:text-emerald-400/85">合规净用地面积</div>
                      <div className="text-sm font-medium font-mono tabular-nums text-emerald-600 dark:text-emerald-400 mt-1">
                        {formatComplianceArea(model.metrics.netUsableAreaM2)}
                      </div>
                    </div>
                  </div>
                  {model.metrics.constraintBreakdowns && model.metrics.constraintBreakdowns.length > 1 && (
                    <div className="rounded-lg p-2.5 bg-on-background/[0.02] border border-outline space-y-1.5">
                      <div className="text-xs font-medium text-on-background/60">多约束分项压占明细</div>
                      <ul className="space-y-1">
                        {model.metrics.constraintBreakdowns.map((item, idx) => {
                          const hasOverlap = item.overlapAreaM2 > 0;
                          return (
                            <li
                              key={`${item.label}-${idx}`}
                              className="flex items-center justify-between gap-2 text-xs text-on-background/75"
                            >
                              <div className="flex items-center gap-1.5 min-w-0">
                                <span className="truncate">{item.label}</span>
                                {!hasOverlap ? (
                                  <span className="shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium bg-emerald-500/12 text-emerald-700 dark:text-emerald-300 border border-emerald-500/25">
                                    未压占
                                  </span>
                                ) : item.rigidity === 'HARD_VETO' ? (
                                  <span className="shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium bg-red-600/15 text-red-700 dark:text-red-300 border border-red-600/30">
                                    刚性否决
                                  </span>
                                ) : item.rigidity === 'DEDUCTIBLE_SETBACK' ? (
                                  <span className="shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30">
                                    可扣减退距
                                  </span>
                                ) : item.rigidity === 'ADVISORY' ? (
                                  <span className="shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium bg-sky-500/15 text-sky-700 dark:text-sky-300 border border-sky-500/30">
                                    提示建议
                                  </span>
                                ) : null}
                              </div>
                              <span
                                className={cn(
                                  'font-mono tabular-nums shrink-0',
                                  hasOverlap
                                    ? 'text-red-600 dark:text-red-400'
                                    : 'text-emerald-600 dark:text-emerald-400'
                                )}
                              >
                                {formatComplianceArea(item.overlapAreaM2)}
                              </span>
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  )}
                  <p className="text-xs text-on-background/50">{model.metrics.crsNote}</p>
                  {model.metrics.boundaryBasisNote && (
                    <p className="text-xs text-on-background/60">{model.metrics.boundaryBasisNote}</p>
                  )}
                </div>
              ) : (
                <p className="text-xs text-on-background/50">
                  暂未获取 PostGIS 叠加计算面积指标。
                </p>
              )}
            </section>

            {/* Rule Evidence Cards */}
            <section className="rounded-xl p-4 bg-surface-container-low/70 border border-outline space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <BookOpen className="w-4 h-4 text-on-background/55" strokeWidth={1.5} />
                  <span className="text-xs font-medium text-on-background/60">
                    引用规范依据
                  </span>
                </div>
                <span className="text-xs font-mono tabular-nums text-on-background/45">
                  {model.rules.length} 条
                </span>
              </div>

              {model.rules.length > 0 ? (
                <div className="space-y-2">
                  {model.rules.map((rule) => {
                    const clickable = Boolean(rule.documentId && onCitationClick);
                    return (
                      <button
                        key={`${rule.evidenceId}-${rule.documentId ?? rule.standardTitle}`}
                        type="button"
                        disabled={!clickable}
                        onClick={() => {
                          if (rule.documentId && onCitationClick) {
                            void onCitationClick(rule.documentId);
                          }
                        }}
                        className={cn(
                          'w-full text-left rounded-xl p-3 border border-outline bg-on-background/[0.025] transition-colors space-y-1.5',
                          clickable
                            ? 'hover:border-primary-container/40 hover:bg-primary-container/[0.05] cursor-pointer'
                            : 'cursor-default'
                        )}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="text-xs font-medium text-on-background leading-snug">
                            {rule.standardTitle}
                          </span>
                          {rule.parameterValueM !== undefined && (
                            <span className="shrink-0 px-1.5 py-0.5 rounded bg-primary-container/15 text-primary-container font-mono tabular-nums text-xs font-medium">
                              {rule.parameterValueM}m
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-xs text-on-background/55">
                          {rule.standardCode && (
                            <span className="font-mono px-1.5 py-0.5 rounded bg-on-background/5">
                              {rule.standardCode}
                            </span>
                          )}
                          <span>{rule.regionScope}</span>
                          <span>· {rule.parameterName}</span>
                        </div>
                        <p className="text-xs text-on-background/70 leading-relaxed line-clamp-3">
                          {rule.clauseSummary}
                        </p>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-on-background/50">暂未绑定规范条文依据。</p>
              )}
            </section>

            {/* Layer Quick Controls */}
            <section className="rounded-xl p-4 bg-surface-container-low/70 border border-outline space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Layers className="w-4 h-4 text-on-background/55" strokeWidth={1.5} />
                  <span className="text-xs font-medium text-on-background/60">
                    审查图层联动
                  </span>
                </div>
                <span className="text-xs font-mono tabular-nums text-on-background/45">
                  {model.layers.length} 层
                </span>
              </div>

              {model.layers.length > 0 ? (
                <div className="space-y-2">
                  {model.layers.map((layer) => (
                    <div
                      key={layer.layerRef ?? layer.label}
                      className="flex items-center justify-between gap-2 rounded-lg px-3 py-2 bg-on-background/[0.025] border border-outline"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="w-2 h-2 rounded-full shrink-0"
                          style={{ backgroundColor: layer.accentHex }}
                        />
                        <span
                          className={cn(
                            'text-xs truncate',
                            layer.visible ? 'text-on-background/85 font-medium' : 'text-on-background/45'
                          )}
                          title={layer.label}
                        >
                          {layer.label}
                        </span>
                      </div>
                      {layer.layerRef && (
                        <div className="flex items-center gap-1 shrink-0">
                          {onFitLayer && (
                            <button
                              type="button"
                              aria-label={`定位图层 ${layer.label}`}
                              title="缩放定位"
                              onClick={() => void onFitLayer(layer.layerRef!)}
                              className="w-7 h-7 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-primary-container/15 text-on-background/60 hover:text-primary-container transition-colors cursor-pointer"
                            >
                              <Crosshair className="w-3.5 h-3.5" strokeWidth={1.5} />
                            </button>
                          )}
                          {onToggleLayerVisibility && (
                            <button
                              type="button"
                              aria-label={`${layer.visible ? '隐藏' : '显示'}图层 ${layer.label}`}
                              title={layer.visible ? '隐藏图层' : '显示图层'}
                              onClick={() => void onToggleLayerVisibility(layer.layerRef!, !layer.visible)}
                              className="w-7 h-7 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 text-on-background/60 hover:text-on-background transition-colors cursor-pointer"
                            >
                              {layer.visible ? (
                                <Eye className="w-3.5 h-3.5" strokeWidth={1.5} />
                              ) : (
                                <EyeOff className="w-3.5 h-3.5 opacity-50" strokeWidth={1.5} />
                              )}
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-on-background/50">尚未渲染审查矢量图层。</p>
              )}
            </section>
          </>
        )}
      </div>

      {/* Export Footer */}
      {model.hasActivity && (
        <div
          className="px-4 py-3 shrink-0 glass-light border-t border-outline space-y-2"
          style={glassLightStyle}
        >
          {exportNotice && (
            <div
              role="status"
              aria-live="polite"
              data-testid="compliance-export-notice"
              className={cn(
                'flex items-start justify-between gap-2 rounded-lg px-2.5 py-2 text-xs border leading-relaxed',
                exportNotice.tone === 'warning'
                  ? 'bg-amber-500/12 border-amber-500/30 text-amber-700 dark:text-amber-300'
                  : 'bg-emerald-500/12 border-emerald-500/30 text-emerald-700 dark:text-emerald-300',
              )}
            >
              <span>{exportNotice.message}</span>
              <button
                type="button"
                aria-label="关闭导出提示"
                onClick={() => setExportNotice(null)}
                className="shrink-0 p-0.5 rounded hover:bg-on-background/10 cursor-pointer"
              >
                <X className="w-3.5 h-3.5" strokeWidth={1.5} />
              </button>
            </div>
          )}
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={handleExportReport}
              aria-label="导出合规审查报告"
              className="flex items-center justify-center gap-1.5 px-2.5 py-2 rounded-lg text-xs font-medium bg-primary-container/12 hover:bg-primary-container/20 text-primary-container border border-primary-container/30 transition-colors cursor-pointer"
            >
              <FileDown className="w-3.5 h-3.5 shrink-0" strokeWidth={1.5} />
              <span>导出预审报告</span>
            </button>
            <button
              type="button"
              onClick={handleExportGeoJson}
              disabled={exportableLayerRefs.length === 0 && model.layers.length === 0}
              aria-label="导出审查成果 GeoJSON"
              className="flex items-center justify-center gap-1.5 px-2.5 py-2 rounded-lg text-xs font-medium bg-on-background/5 hover:bg-on-background/10 text-on-background/80 border border-outline transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <MapPin className="w-3.5 h-3.5 shrink-0" strokeWidth={1.5} />
              <span>导出 GeoJSON</span>
            </button>
          </div>
        </div>
      )}
    </aside>
  );
};
