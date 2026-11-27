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
  Sparkles,
  Ruler,
} from 'lucide-react';
import { cn } from '../../lib/utils';
import { glassLightStyle, glassStyle } from '../../lib/glass';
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
      return <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />;
    case 'running':
      return <Loader2 className="w-3.5 h-3.5 text-primary-container animate-spin shrink-0" />;
    case 'failed':
      return <XCircle className="w-3.5 h-3.5 text-red-500 shrink-0" />;
    default:
      return <Circle className="w-3.5 h-3.5 text-on-background/25 shrink-0" />;
  }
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

  return (
    <aside
      aria-label="合规审查结果面板"
      className={cn(
        'h-full flex flex-col rounded-2xl overflow-hidden glass border border-outline shadow-xl',
        className
      )}
      style={{
        ...glassStyle,
        border: '0.5px solid var(--color-outline)',
        boxShadow: '0 8px 32px rgba(0,0,0,0.12)',
      }}
    >
      {/* Header */}
      <div
        className="px-4 py-3.5 flex items-center justify-between shrink-0 glass-light"
        style={{ ...glassLightStyle, borderBottom: '0.5px solid var(--color-outline)' }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0"
            style={{
              background: 'rgba(240,112,64,0.12)',
              border: '0.5px solid rgba(240,112,64,0.28)',
              boxShadow: '0 0 12px rgba(240,112,64,0.15)',
            }}
          >
            <ShieldCheck className="w-4 h-4" style={{ color: '#f07040' }} />
          </div>
          <div className="min-w-0">
            <h2 className="text-[14.5px] font-semibold tracking-wide font-headline text-on-background truncate">
              合规审查结果
            </h2>
            <p className="text-[11px] text-on-background/50 truncate">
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
            className="w-7 h-7 rounded-lg flex items-center justify-center transition-all bg-on-background/5 hover:bg-on-background/10 border border-on-background/5 cursor-pointer"
          >
            <PanelRightClose className="w-3.5 h-3.5 text-on-background/55" />
          </button>
        )}
      </div>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar p-4 space-y-4">
        {/* 4-Step Progress Strip */}
        <section aria-label="审查进度" className="rounded-xl p-3 bg-surface-container-low/65 border border-outline">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-on-background/50">
              审查流程进度
            </span>
            <span className="text-[10.5px] font-mono text-on-background/40">
              {model.steps.filter((s) => s.status === 'completed').length}/{model.steps.length}
            </span>
          </div>
          <div className="grid grid-cols-4 gap-1.5">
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
                <span className="text-[11px] font-medium text-on-background/85 leading-tight">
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
            className="rounded-xl p-4 bg-surface-container-low/65 border border-outline space-y-3"
          >
            <div className="flex items-center gap-2 text-on-background/85">
              <Sparkles className="w-4 h-4 text-primary-container shrink-0" />
              <span className="text-xs font-semibold">准备开展建设项目选址合规审查</span>
            </div>
            <p className="text-xs leading-relaxed text-on-background/60">
              在右侧对话区通过 📎 导入拟建地块（GeoJSON / Shapefile）并输入核查指令，系统将自动串联「查规范 → 查底图 → PostGIS 退距与压占计算 → 黄/红/绿分层渲染」并在此同步呈现双证据报告。
            </p>
            {onFillExamplePrompt && (
              <button
                type="button"
                onClick={() => onFillExamplePrompt(EXAMPLE_COMPLIANCE_PROMPT)}
                className="w-full px-3 py-2 rounded-xl text-xs font-semibold transition-all cursor-pointer flex items-center justify-center gap-1.5 border border-primary-container/35 bg-primary-container/12 text-primary-container hover:bg-primary-container/20"
              >
                <Sparkles className="w-3.5 h-3.5" />
                填入示例：双流区高速退距核查
              </button>
            )}
          </section>
        ) : (
          <>
            {/* Verdict Badge Card */}
            <section
              data-verdict={model.verdict}
              className="rounded-xl p-3.5 bg-surface-container-low/70 border border-outline space-y-2"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-on-background/50">
                  合规判定结论
                </span>
                <span
                  className={cn(
                    'inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11.5px] font-semibold border',
                    verdictMeta.badgeClass
                  )}
                >
                  <VerdictIcon className="w-3.5 h-3.5" />
                  {verdictMeta.label}
                </span>
              </div>
              <p className="text-xs leading-relaxed text-on-background/85">{model.verdictReason}</p>
              {model.verdict === 'INSUFFICIENT_EVIDENCE' && model.missingEvidenceNotes.length > 0 && (
                <ul className="pt-1 space-y-1 border-t border-outline/60">
                  {model.missingEvidenceNotes.map((note, idx) => (
                    <li key={idx} className="text-[11px] text-amber-600 dark:text-amber-400/90 leading-relaxed">
                      · {note}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {/* Spatial Metrics Table */}
            <section className="rounded-xl p-3.5 bg-surface-container-low/70 border border-outline space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <Ruler className="w-3.5 h-3.5 text-primary-container" />
                  <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-on-background/60">
                    空间量化指标
                  </span>
                </div>
                {model.metrics && (
                  <span className="text-[10px] font-mono text-on-background/40">WGS84</span>
                )}
              </div>

              {model.metrics ? (
                <div className="space-y-1.5">
                  <div className="grid grid-cols-2 gap-2">
                    <div className="rounded-lg p-2.5 bg-on-background/[0.03] border border-outline">
                      <div className="text-[10.5px] text-on-background/50">原始地块面积</div>
                      <div className="text-xs font-semibold font-mono text-on-background mt-0.5">
                        {formatComplianceArea(model.metrics.siteAreaM2)}
                      </div>
                    </div>
                    <div className="rounded-lg p-2.5 bg-on-background/[0.03] border border-outline">
                      <div className="text-[10.5px] text-on-background/50">安全缓冲距</div>
                      <div className="text-xs font-semibold font-mono text-on-background mt-0.5">
                        {model.metrics.bufferDistanceM !== undefined
                          ? `${model.metrics.bufferDistanceM} m`
                          : '—'}
                      </div>
                    </div>
                    <div className="rounded-lg p-2.5 bg-red-500/8 border border-red-500/20">
                      <div className="text-[10.5px] text-red-600/80 dark:text-red-400/85">压占冲突面积</div>
                      <div className="text-xs font-semibold font-mono text-red-600 dark:text-red-400 mt-0.5">
                        {formatComplianceArea(model.metrics.overlapAreaM2)}
                      </div>
                      <div className="text-[10px] font-mono text-red-600/70 dark:text-red-400/75 mt-0.5">
                        占比 {model.metrics.overlapRatioPct.toFixed(2)}%
                      </div>
                    </div>
                    <div className="rounded-lg p-2.5 bg-emerald-500/8 border border-emerald-500/20">
                      <div className="text-[10.5px] text-emerald-600/80 dark:text-emerald-400/85">合规净用地面积</div>
                      <div className="text-xs font-semibold font-mono text-emerald-600 dark:text-emerald-400 mt-0.5">
                        {formatComplianceArea(model.metrics.netUsableAreaM2)}
                      </div>
                    </div>
                  </div>
                  <p className="text-[10.5px] text-on-background/45 pt-0.5">{model.metrics.crsNote}</p>
                </div>
              ) : (
                <p className="text-xs text-on-background/45">
                  暂未获取 PostGIS 叠加计算面积指标。
                </p>
              )}
            </section>

            {/* Rule Evidence Cards */}
            <section className="rounded-xl p-3.5 bg-surface-container-low/70 border border-outline space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <BookOpen className="w-3.5 h-3.5 text-primary-container" />
                  <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-on-background/60">
                    引用规范依据
                  </span>
                </div>
                <span className="text-[10.5px] font-mono text-on-background/40">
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
                          'w-full text-left rounded-xl p-3 border border-outline bg-on-background/[0.025] transition-all space-y-1.5',
                          clickable
                            ? 'hover:border-primary-container/40 hover:bg-primary-container/[0.05] cursor-pointer'
                            : 'cursor-default'
                        )}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="text-xs font-semibold text-on-background leading-snug">
                            {rule.standardTitle}
                          </span>
                          {rule.parameterValueM !== undefined && (
                            <span className="shrink-0 px-1.5 py-0.5 rounded bg-primary-container/15 text-primary-container font-mono text-[10.5px] font-semibold">
                              {rule.parameterValueM}m
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-[10.5px] text-on-background/55">
                          {rule.standardCode && (
                            <span className="font-mono px-1.5 py-0.5 rounded bg-on-background/5">
                              {rule.standardCode}
                            </span>
                          )}
                          <span>{rule.regionScope}</span>
                          <span>· {rule.parameterName}</span>
                        </div>
                        <p className="text-[11.5px] text-on-background/70 leading-relaxed line-clamp-3">
                          {rule.clauseSummary}
                        </p>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="text-xs text-on-background/45">暂未绑定规范条文依据。</p>
              )}
            </section>

            {/* Layer Quick Controls */}
            <section className="rounded-xl p-3.5 bg-surface-container-low/70 border border-outline space-y-2.5">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5">
                  <Layers className="w-3.5 h-3.5 text-primary-container" />
                  <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-on-background/60">
                    审查图层联动
                  </span>
                </div>
                <span className="text-[10.5px] font-mono text-on-background/40">
                  {model.layers.length} 层
                </span>
              </div>

              {model.layers.length > 0 ? (
                <div className="space-y-1.5">
                  {model.layers.map((layer) => (
                    <div
                      key={layer.layerRef ?? layer.label}
                      className="flex items-center justify-between gap-2 rounded-lg px-2.5 py-2 bg-on-background/[0.025] border border-outline"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="w-2.5 h-2.5 rounded-full shrink-0"
                          style={{ backgroundColor: layer.accentHex }}
                        />
                        <span
                          className={cn(
                            'text-xs truncate',
                            layer.visible ? 'text-on-background/85 font-medium' : 'text-on-background/40'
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
                              className="w-6 h-6 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-primary-container/15 text-on-background/60 hover:text-primary-container transition-colors cursor-pointer"
                            >
                              <Crosshair className="w-3.5 h-3.5" />
                            </button>
                          )}
                          {onToggleLayerVisibility && (
                            <button
                              type="button"
                              aria-label={`${layer.visible ? '隐藏' : '显示'}图层 ${layer.label}`}
                              title={layer.visible ? '隐藏图层' : '显示图层'}
                              onClick={() => void onToggleLayerVisibility(layer.layerRef!, !layer.visible)}
                              className="w-6 h-6 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 text-on-background/60 hover:text-on-background transition-colors cursor-pointer"
                            >
                              {layer.visible ? (
                                <Eye className="w-3.5 h-3.5" />
                              ) : (
                                <EyeOff className="w-3.5 h-3.5 opacity-50" />
                              )}
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs text-on-background/45">尚未渲染审查矢量图层。</p>
              )}
            </section>
          </>
        )}
      </div>
    </aside>
  );
};
