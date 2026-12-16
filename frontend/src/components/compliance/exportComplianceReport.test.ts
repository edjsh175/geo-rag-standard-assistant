import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';
import {
  buildComplianceReportMarkdown,
  escapeMdTableCell,
  sanitizeFilename,
} from './exportComplianceReport';
import type { ComplianceReviewPanelModel } from './types';

describe('exportComplianceReport', () => {
  test('generates structured dual-evidence markdown report with hard veto warning and multi-constraint table', () => {
    const model: ComplianceReviewPanelModel & { originalQuery?: string } = {
      turnId: 'turn-1',
      verdict: 'CONFLICT',
      verdictReason: '拟建地块与安全管控带存在压占冲突，压占面积 6,502.33 m²（占比 54.31%）。',
      rigidityTier: 'HARD_VETO',
      hardVetoReasons: ['涉及生态保护红线压占，须依法避让。'],
      activeRegionName: '成都市双流区',
      originalQuery: '核查双流拟建地块与京昆高速退距及生态保护红线的合规压占情况',
      hasActivity: true,
      steps: [
        { key: 'rules', label: '查规范', status: 'completed' },
        { key: 'baseline', label: '查底图', status: 'completed' },
        { key: 'spatial', label: '空间计算', status: 'completed' },
        { key: 'render', label: '分层渲染', status: 'completed' },
      ],
      metrics: {
        siteAreaM2: 11972.41,
        bufferDistanceM: 30,
        overlapAreaM2: 6502.33,
        overlapRatioPct: 54.31,
        netUsableAreaM2: 5470.08,
        crsNote: 'PostGIS geography (WGS84 测地计算)',
        boundaryBasisNote: '几何基准：含中心线半幅修正 +15 m（实际缓冲半径 45 m）',
        constraintBreakdowns: [
          { label: '京昆高速 30m 管控带', bufferDistanceM: 30, overlapAreaM2: 5005.08, rigidity: 'DEDUCTIBLE_SETBACK' },
          { label: '生态保护红线', overlapAreaM2: 1497.26, rigidity: 'HARD_VETO' },
          { label: '风景名胜协调区', overlapAreaM2: 120.0, rigidity: 'ADVISORY' },
        ],
      },
      rules: [
        {
          evidenceId: '8f14e45f-ea9c-4c32-8a45-123456789abc',
          standardCode: 'GWY-593',
          standardTitle: '公路安全保护条例（国务院令第593号）',
          regionScope: '全国 (GB/法规)',
          clauseSummary: '属于高速公路的，公路建筑控制区不少于30米。',
          parameterName: '公路建筑控制区退距',
          parameterValueM: 30,
        },
      ],
      layers: [
        { role: 'overlap_conflict', label: '[压占冲突] 并集压占区', visible: true, accentHex: '#dc2626', featureCount: 2 },
      ],
      missingEvidenceNotes: [],
    };

    const md = buildComplianceReportMarkdown(model, new Date('2026-12-09T12:00:00Z'));
    assert.ok(md.includes('# 建设项目选址合规预审报告'));
    assert.ok(md.includes('成都市双流区'));
    assert.ok(md.includes('原始审查问题'));
    assert.ok(md.includes('核查双流拟建地块与京昆高速退距及生态保护红线的合规压占情况'));
    assert.ok(md.includes('刚性禁建否决警示'));
    assert.ok(md.includes('6,502.33 m²'));
    assert.ok(md.includes('5,470.08 m²'));
    assert.ok(md.includes('`GWY-593`'));
    assert.ok(md.includes('`8f14e45f-ea9c-4c32-8a45-123456789abc`'));
    assert.ok(md.includes('多约束分项压占明细'));
    assert.ok(md.includes('刚性禁建否决'));
    assert.ok(md.includes('可扣减退距'));
    assert.ok(md.includes('提示建议'));
    // Ensure planar ecological redline shows "—" instead of a bogus buffer distance
    assert.ok(md.includes('| 生态保护红线 | — | 刚性禁建否决'));
  });

  test('accepts options object with originalQuery override', () => {
    const model: ComplianceReviewPanelModel = {
      turnId: 'turn-opt',
      verdict: 'COMPLIANT',
      verdictReason: '拟建地块未压占安全管控带。',
      activeRegionName: '杭州市',
      hasActivity: true,
      steps: [],
      metrics: null,
      rules: [],
      layers: [],
      missingEvidenceNotes: [],
    };
    const md = buildComplianceReportMarkdown(model, {
      generatedAt: new Date('2026-12-09T12:00:00Z'),
      originalQuery: '核查杭州河道退距',
    });
    assert.ok(md.includes('- **原始审查问题**：核查杭州河道退距'));
  });

  test('escapes pipe and newline characters in markdown table cells and sanitizes Windows filenames', () => {
    assert.equal(escapeMdTableCell('高速|控制区\n30m `ev`'), "高速\\|控制区 30m 'ev'");
    assert.equal(sanitizeFilename('报告:双流/区*2026?.md'), '报告_双流_区_2026_.md');
  });
});
