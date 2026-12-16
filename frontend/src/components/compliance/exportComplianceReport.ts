import { formatComplianceArea } from './projectComplianceReview';
import type { ComplianceReviewPanelModel, ConstraintRigidity } from './types';

const VERDICT_LABEL: Record<ComplianceReviewPanelModel['verdict'], string> = {
  COMPLIANT: '合规通过',
  CONFLICT: '存在压占冲突',
  INSUFFICIENT_EVIDENCE: '证据不足',
};

const RIGIDITY_LABEL: Record<ConstraintRigidity, string> = {
  HARD_VETO: '刚性禁建否决（一票否决）',
  DEDUCTIBLE_SETBACK: '可扣减退距',
  ADVISORY: '提示建议',
};

export interface ComplianceReportExportOptions {
  generatedAt?: Date;
  originalQuery?: string;
}

export type ReportableComplianceModel = ComplianceReviewPanelModel & {
  originalQuery?: string;
  metrics:
    | (NonNullable<ComplianceReviewPanelModel['metrics']> & {
        boundaryBasisNotes?: string[];
      })
    | null;
};

export function escapeMdTableCell(value: string): string {
  return String(value ?? '')
    .replace(/\r?\n/g, ' ')
    .replace(/\|/g, '\\|')
    .replace(/`/g, "'")
    .trim();
}

export function sanitizeFilename(filename: string): string {
  const cleaned = String(filename ?? '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, '_')
    .replace(/_{2,}/g, '_')
    .replace(/^[._]+|[._]+$/g, '');
  return cleaned || 'export.txt';
}

/**
 * 生成结构化、双证据绑定的《建设项目选址合规预审报告》Markdown 文本。
 */
export function buildComplianceReportMarkdown(
  model: ReportableComplianceModel,
  generatedAtOrOptions: Date | ComplianceReportExportOptions = new Date(),
): string {
  const generatedAt =
    generatedAtOrOptions instanceof Date
      ? generatedAtOrOptions
      : (generatedAtOrOptions.generatedAt ?? new Date());
  const rawQuery =
    generatedAtOrOptions instanceof Date
      ? model.originalQuery
      : (generatedAtOrOptions.originalQuery ?? model.originalQuery);
  const originalQuery = typeof rawQuery === 'string' ? rawQuery.replace(/\r?\n/g, ' ').trim() : '';

  const timestamp = generatedAt.toLocaleString('zh-CN', { hour12: false });
  const regionText = model.activeRegionName || '未指定行政区（默认范围）';
  const lines: string[] = [
    '# 建设项目选址合规预审报告',
    '',
    `- **生成时间**：${timestamp}`,
    `- **审查行政区**：${regionText}`,
  ];

  if (originalQuery) {
    lines.push(`- **原始审查问题**：${originalQuery}`);
  }

  lines.push(`- **综合判定结论**：**${VERDICT_LABEL[model.verdict]}**`);

  if (model.rigidityTier) {
    lines.push(`- **管控刚性级别**：${RIGIDITY_LABEL[model.rigidityTier]}`);
  }

  lines.push('', '## 一、审查结论与处置建议', '', model.verdictReason);

  if (model.verdict === 'CONFLICT' && model.rigidityTier === 'HARD_VETO' && model.hardVetoReasons?.length) {
    lines.push('', '> **[刚性禁建否决警示]**');
    for (const reason of model.hardVetoReasons) {
      const safeReason = String(reason).replace(/\r?\n/g, ' ').trim();
      lines.push(`> - ${safeReason}`);
    }
  }

  if (model.metrics) {
    const m = model.metrics;
    const bufferLabel =
      m.bufferDistancesM && m.bufferDistancesM.length > 1
        ? m.bufferDistancesM.map((d) => `${d} m`).join(' / ')
        : m.bufferDistanceM !== undefined
          ? `${m.bufferDistanceM} m`
          : '—';
    lines.push(
      '',
      '## 二、PostGIS 空间量化指标（WGS84 测地计算）',
      '',
      '| 指标项 | 核算数值 | 说明 |',
      '| :--- | ---: | :--- |',
      `| 原始拟建地块面积 | ${formatComplianceArea(m.siteAreaM2)} | 上传待审地块矢量 |`,
      `| 安全退距缓冲距 | ${bufferLabel} | 绑定规范条文参数 |`,
      `| 压占冲突面积 | ${formatComplianceArea(m.overlapAreaM2)} | 占比 ${m.overlapRatioPct.toFixed(2)}% |`,
      `| 扣减后合规净用地面积 | ${formatComplianceArea(m.netUsableAreaM2)} | 扣除压占并集后剩余净地 |`,
    );
    const basisNotes = m.boundaryBasisNotes?.filter((note) => note.trim().length > 0) ?? [];
    if (basisNotes.length > 1) {
      lines.push('', '- **几何基准说明**：');
      for (const note of basisNotes) {
        lines.push(`  - ${note}`);
      }
    } else if (m.boundaryBasisNote) {
      lines.push('', `- **几何基准说明**：${m.boundaryBasisNote}`);
    }
    lines.push(`- **计算引擎说明**：${m.crsNote}`);

    if (m.constraintBreakdowns && m.constraintBreakdowns.length > 1) {
      lines.push(
        '',
        '### 多约束分项压占明细',
        '',
        '| 约束项 | 缓冲退距 | 管控刚性级别 | 压占面积 | 状态 |',
        '| :--- | ---: | :--- | ---: | :--- |',
      );
      for (const item of m.constraintBreakdowns) {
        const bufferText = item.bufferDistanceM !== undefined ? `${item.bufferDistanceM} m` : '—';
        const rigidity = item.rigidity ? RIGIDITY_LABEL[item.rigidity] : '—';
        const status = item.overlapAreaM2 > 0 ? '存在压占' : '未压占';
        lines.push(
          `| ${escapeMdTableCell(item.label)} | ${bufferText} | ${rigidity} | ${formatComplianceArea(item.overlapAreaM2)} | ${status} |`,
        );
      }
    }
  }

  lines.push('', '## 三、引用规范依据与证据溯源', '');
  if (model.rules.length > 0) {
    lines.push(
      '| 规范编号 | 标准名称 | 适用范围 | 管控参数 | 退距阈值 | Evidence ID |',
      '| :--- | :--- | :--- | :--- | ---: | :--- |',
    );
    for (const rule of model.rules) {
      const codeText = rule.standardCode ? `\`${escapeMdTableCell(rule.standardCode)}\`` : '—';
      const distText = rule.parameterValueM !== undefined ? `${rule.parameterValueM} m` : '—';
      lines.push(
        `| ${codeText} | ${escapeMdTableCell(rule.standardTitle)} | ${escapeMdTableCell(rule.regionScope)} | ${escapeMdTableCell(rule.parameterName)} | ${distText} | \`${escapeMdTableCell(rule.evidenceId)}\` |`,
      );
    }
    lines.push('');
    for (const rule of model.rules) {
      const codePrefix = rule.standardCode ? `[${escapeMdTableCell(rule.standardCode)}] ` : '';
      lines.push(
        `- **${codePrefix}${escapeMdTableCell(rule.standardTitle)}**（Evidence ID: \`${escapeMdTableCell(rule.evidenceId)}\`）：${String(rule.clauseSummary).replace(/\r?\n/g, ' ').trim()}`,
      );
    }
  } else {
    lines.push('暂未绑定具体规范条文证据。');
  }

  if (model.layers.length > 0) {
    lines.push('', '## 四、WebGIS 审查成果图层清单', '');
    for (const layer of model.layers) {
      lines.push(
        `- **${escapeMdTableCell(layer.label)}**（角色：\`${layer.role}\`${layer.featureCount !== undefined ? `，要素数：${layer.featureCount}` : ''}）`,
      );
    }
  }

  lines.push(
    '',
    '---',
    '',
    '*声明：本报告由 GeoAI 规划合规审查系统自动生成，基于公开现行标准条文与 PostGIS WGS84 测地计算，定位为建设项目选址辅助预审参考，不替代法定勘测定界与主管部门正式审批。*',
    '',
  );

  return lines.join('\n');
}

export function downloadTextFile(content: string, filename: string, mimeType: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return;
  const safeName = sanitizeFilename(filename);
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = safeName;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
