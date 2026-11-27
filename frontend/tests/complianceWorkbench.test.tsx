import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  classifyComplianceLayerRole,
  COMPLIANCE_LAYER_STYLES,
} from '../src/gis/complianceLayerPresets';
import { mergeVectorStyle, defaultVectorStyle } from '../src/gis/styleContract';
import {
  hasComplianceAnalysisSignal,
  projectComplianceReview,
} from '../src/components/compliance/projectComplianceReview';
import { ComplianceResultPanel } from '../src/components/compliance/ComplianceResultPanel';
import { GroupedLayerPanel } from '../src/components/compliance/GroupedLayerPanel';
import {
  COMPLIANCE_PANEL_GAP,
  COMPLIANCE_PANEL_WIDTH,
  getMapFitPadding,
} from '../src/lib/mapViewport';
import type { AgentTurnViewModel } from '../src/components/agent/types';
import type { Citation } from '../src/types';
import type { UserVectorLayerState } from '../src/gis/contracts';

const makeUserLayer = (
  layerRef: string,
  name: string,
  visible = true
): UserVectorLayerState => ({
  layer_ref: layerRef,
  name,
  geometry_types: ['Polygon'],
  feature_count: 1,
  feature_refs: [`uf_${layerRef}`],
  visible,
  style: defaultVectorStyle(),
});

const SAMPLE_CITATIONS: Citation[] = [
  {
    document_id: 'doc-highway-2011',
    title: '公路安全保护条例（国务院令第593号）',
    excerpt: '第十一条 公路建筑控制区的范围，从公路用地外缘起向外的距离标准为：高速公路不少于30米。',
    confidence: 0.96,
  },
];

describe('complianceLayerPresets', () => {
  test('all preset styles satisfy styleContract #RRGGBB validation', () => {
    for (const style of Object.values(COMPLIANCE_LAYER_STYLES)) {
      const merged = mergeVectorStyle(defaultVectorStyle(), style);
      assert.match(merged.stroke.color, /^#[0-9a-f]{6}$/);
      assert.match(merged.fill.color, /^#[0-9a-f]{6}$/);
    }
  });

  test('classifyComplianceLayerRole classifies layer names deterministically', () => {
    assert.equal(classifyComplianceLayerRole('[待审地块] 双流拟建项目'), 'site');
    assert.equal(classifyComplianceLayerRole('site_conflict.geojson'), 'site');
    assert.equal(classifyComplianceLayerRole('[管控带] 成雅高速30m安全退距'), 'buffer_zone');
    assert.equal(classifyComplianceLayerRole('highway_buffer_30m'), 'buffer_zone');
    assert.equal(classifyComplianceLayerRole('[压占冲突] 拟建地块压占区'), 'overlap_conflict');
    assert.equal(classifyComplianceLayerRole('site_overlap_intersection'), 'overlap_conflict');
    assert.equal(classifyComplianceLayerRole('[合规净用地] 扣减后可用地块'), 'net_usable');
    assert.equal(classifyComplianceLayerRole('net_usable_difference'), 'net_usable');
    assert.equal(classifyComplianceLayerRole('成雅高速底图线'), 'baseline_feature');
    assert.equal(classifyComplianceLayerRole(''), 'baseline_feature');
  });
});

describe('projectComplianceReview', () => {
  test('projects CONFLICT verdict with spatial metrics, 4 completed steps, rules and layers', () => {
    const turn: AgentTurnViewModel = {
      sessionId: 'sess-1',
      turnId: 'turn-conflict',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'c1',
          toolName: 'retrieve_kb',
          status: 'succeeded',
          arguments: { query: '高速公路 建筑控制区 退距' },
          output: { evidence_ids: ['ev-rule-30m'] },
        },
        {
          kind: 'tool',
          callId: 'c2',
          toolName: 'query_geospatial_data',
          status: 'succeeded',
          arguments: { target_table: 'spatial_control_features' },
          output: { feature_count: 1 },
        },
        {
          kind: 'tool',
          callId: 'c3',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: { distance_m: 30, source_evidence_id: 'ev-rule-30m' },
          output: { distance_m: 30, source_evidence_id: 'ev-rule-30m', area_m2: 18500 },
        },
        {
          kind: 'tool',
          callId: 'c4',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: {
            operation: 'intersection',
            left_area_m2: 24000,
            overlap_area_m2: 4800,
            overlap_ratio_pct: 20,
            net_usable_area_m2: 19200,
            is_overlapping: true,
          },
        },
        {
          kind: 'tool',
          callId: 'c5',
          toolName: 'render_geojson_layer',
          status: 'succeeded',
          arguments: { name: '[压占冲突] 高速退距压占区' },
          output: { layer_ref: 'ul_conflict', name: '[压占冲突] 高速退距压占区', feature_count: 1 },
        },
      ],
    };

    const userLayers = [
      makeUserLayer('ul_site', '[待审地块] 双流拟建用地'),
      makeUserLayer('ul_buf', '[管控带] 高速30m管控带'),
      makeUserLayer('ul_conflict', '[压占冲突] 高速退距压占区'),
      makeUserLayer('ul_net', '[合规净用地] 扣减后可用地'),
    ];

    const model = projectComplianceReview({
      turn,
      citations: SAMPLE_CITATIONS,
      userLayers,
      activeRegionName: '双流区',
    });

    assert.equal(model.verdict, 'CONFLICT');
    assert.equal(model.hasActivity, true);
    assert.equal(model.activeRegionName, '双流区');
    assert.equal(model.steps.every((step) => step.status === 'completed'), true);
    assert.ok(model.metrics);
    assert.equal(model.metrics.siteAreaM2, 24000);
    assert.equal(model.metrics.bufferDistanceM, 30);
    assert.equal(model.metrics.overlapAreaM2, 4800);
    assert.equal(model.metrics.overlapRatioPct, 20);
    assert.equal(model.metrics.netUsableAreaM2, 19200);
    assert.equal(model.rules.length, 1);
    assert.equal(model.rules[0].evidenceId, 'ev-rule-30m');
    assert.equal(model.rules[0].parameterValueM, 30);
    assert.equal(model.layers.length, 4);
    assert.equal(hasComplianceAnalysisSignal(turn, userLayers), true);
  });

  test('projects COMPLIANT verdict when overlap area is 0 and rules exist', () => {
    const turn: AgentTurnViewModel = {
      sessionId: 'sess-1',
      turnId: 'turn-ok',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'c1',
          toolName: 'retrieve_kb',
          status: 'succeeded',
          output: { evidence_ids: ['ev-rule-30m'] },
        },
        {
          kind: 'tool',
          callId: 'c2',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: { distance_m: 30, source_evidence_id: 'ev-rule-30m' },
          output: { distance_m: 30 },
        },
        {
          kind: 'tool',
          callId: 'c3',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: {
            operation: 'intersection',
            left_area_m2: 15000,
            overlap_area_m2: 0,
            overlap_ratio_pct: 0,
            net_usable_area_m2: 15000,
            is_overlapping: false,
          },
        },
      ],
    };

    const model = projectComplianceReview({
      turn,
      citations: SAMPLE_CITATIONS,
      userLayers: [],
    });

    assert.equal(model.verdict, 'COMPLIANT');
    assert.ok(model.metrics);
    assert.equal(model.metrics.overlapAreaM2, 0);
    assert.equal(model.metrics.netUsableAreaM2, 15000);
  });

  test('projects INSUFFICIENT_EVIDENCE when rules or overlay metrics are missing', () => {
    const turn: AgentTurnViewModel = {
      sessionId: 'sess-1',
      turnId: 'turn-missing',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'c1',
          toolName: 'create_buffer',
          status: 'failed',
          error: 'invalid source_evidence_id',
        },
      ],
    };

    const model = projectComplianceReview({
      turn,
      citations: [],
      userLayers: [],
    });

    assert.equal(model.verdict, 'INSUFFICIENT_EVIDENCE');
    assert.equal(model.metrics, null);
    assert.ok(model.missingEvidenceNotes.length >= 2);
  });
});

describe('ComplianceResultPanel & GroupedLayerPanel rendering', () => {
  test('renders empty state with example prompt button when idle', () => {
    const idleModel = projectComplianceReview({ turn: null, citations: [], userLayers: [] });
    const html = renderToStaticMarkup(
      <ComplianceResultPanel
        model={idleModel}
        onFillExamplePrompt={() => {}}
      />
    );
    assert.match(html, /compliance-empty-state/);
    assert.match(html, /双流区高速退距核查/);
    assert.match(html, /查规范/);
    assert.match(html, /分层渲染/);
  });

  test('renders conflict verdict, formatted areas, rule evidence and layer controls', () => {
    const model = projectComplianceReview({
      turn: {
        sessionId: 's',
        turnId: 't-render',
        status: 'published',
        items: [
          {
            kind: 'tool',
            callId: 'c1',
            toolName: 'create_buffer',
            status: 'succeeded',
            output: { distance_m: 30, source_evidence_id: 'ev-1' },
          },
          {
            kind: 'tool',
            callId: 'c2',
            toolName: 'spatial_overlay',
            status: 'succeeded',
            arguments: { operation: 'intersection' },
            output: {
              operation: 'intersection',
              left_area_m2: 24000,
              overlap_area_m2: 4800,
              overlap_ratio_pct: 20,
              net_usable_area_m2: 19200,
              is_overlapping: true,
            },
          },
        ],
      },
      citations: SAMPLE_CITATIONS,
      userLayers: [makeUserLayer('ul_conflict', '[压占冲突] 高速压占区')],
      activeRegionName: '双流区',
    });

    const html = renderToStaticMarkup(
      <ComplianceResultPanel
        model={model}
        onCitationClick={() => {}}
        onFitLayer={() => {}}
        onToggleLayerVisibility={() => {}}
      />
    );

    assert.match(html, /data-verdict="CONFLICT"/);
    assert.match(html, /存在压占冲突/);
    assert.match(html, /2\.40 公顷/);
    assert.match(html, /4,800 m²/);
    assert.match(html, /20\.00%/);
    assert.match(html, /公路安全保护条例/);
    assert.match(html, /\[压占冲突\] 高速压占区/);
  });

  test('GroupedLayerPanel renders all 3 business groups with base and user layers', () => {
    const html = renderToStaticMarkup(
      <GroupedLayerPanel
        baseLayers={{ admin: true, wms: false }}
        userLayers={[
          makeUserLayer('ul_base', '成雅高速中心线'),
          makeUserLayer('ul_site', '[待审地块] 双流拟建地块'),
          makeUserLayer('ul_buf', '[管控带] 30m安全退距带'),
          makeUserLayer('ul_conflict', '[压占冲突] 压占冲突区'),
          makeUserLayer('ul_net', '[合规净用地] 合规净用地'),
        ]}
        onToggleBaseLayer={() => {}}
        onToggleUserLayer={() => {}}
        onFitUserLayer={() => {}}
      />
    );

    assert.match(html, /data-layer-group="baseline"/);
    assert.match(html, /data-layer-group="site"/);
    assert.match(html, /data-layer-group="result"/);
    assert.match(html, /行政区划/);
    assert.match(html, /卫星底图/);
    assert.match(html, /成雅高速中心线/);
    assert.match(html, /\[待审地块\] 双流拟建地块/);
    assert.match(html, /\[管控带\] 30m安全退距带/);
    assert.match(html, /\[压占冲突\] 压占冲突区/);
    assert.match(html, /\[合规净用地\] 合规净用地/);
  });

  test('getMapFitPadding accounts for expanded compliance panel width', () => {
    const basePadding = getMapFitPadding('standard', 1920);
    const compliancePadding = getMapFitPadding(
      'standard',
      1920,
      COMPLIANCE_PANEL_WIDTH + COMPLIANCE_PANEL_GAP
    );
    assert.equal(basePadding[1], 484);
    assert.equal(
      compliancePadding[1],
      basePadding[1] + COMPLIANCE_PANEL_WIDTH + COMPLIANCE_PANEL_GAP
    );
  });
});
