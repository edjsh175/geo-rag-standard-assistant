import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';
import View from 'ol/View';
import {
  extractStandardCode,
  inferConstraintRigidity,
  projectComplianceReview,
} from './projectComplianceReview';
import { resolveGeoJsonExportAttempt } from './ComplianceResultPanel';
import { createUserVectorCapabilities } from '../../gis/userVectorCapabilities';
import { extractPostgisAuthoritativeArea } from '../OpenLayersMap';
import {
  extractDocumentChunkCount,
  extractDocumentStandardCode,
  extractPolicyClauseBlocks,
} from '../KnowledgeBaseDrawer';
import type { AgentTurnViewModel } from '../agent/types';
import type { Citation } from '../../types';

describe('projectComplianceReview hardening (4 bug fixes)', () => {
  test('STANDARD_CODE_REGEX matches GWY, ZRB, DB5101-RIVER, DB33-RIVER and standard GB/DB codes without false positives', () => {
    assert.equal(extractStandardCode('公路安全保护条例（GWY-593）'), 'GWY-593');
    assert.equal(extractStandardCode('铁路安全管理条例 GWY-639'), 'GWY-639');
    assert.equal(extractStandardCode('自然资源部 ZRB-2022-142 关于加强生态保护红线管理的通知'), 'ZRB-2022-142');
    assert.equal(extractStandardCode('成都市河道管理条例 DB5101-RIVER-2016'), 'DB5101-RIVER-2016');
    assert.equal(extractStandardCode('浙江省河道管理条例（DB33-RIVER-2020）'), 'DB33-RIVER-2020');
    assert.equal(extractStandardCode('DB62/T 446-2019 河湖及水利工程土地划界标准'), 'DB62/T 446-2019');
    assert.equal(extractStandardCode('GB 50016-2014 建筑设计防火规范'), 'GB 50016-2014');
    assert.equal(extractStandardCode('JTG B01-2014 公路工程技术标准'), 'JTG B01-2014');
    assert.equal(extractStandardCode('SLOPE 15% and GBK text'), undefined);
    assert.equal(extractStandardCode('TD-ABC without digits'), undefined);
  });

  test('consumes authoritative backend rigidity_tier from spatial_overlay before falling back to keyword heuristics', () => {
    // Generic label that would NOT match HARD_VETO keywords, but backend says HARD_VETO
    const vetoTurn: AgentTurnViewModel = {
      sessionId: 'sess-auth',
      turnId: 'turn-auth-veto',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'o1',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: {
            operation: 'intersection',
            constraint_label: '专项管控片区A',
            rigidity_tier: 'HARD_VETO',
            left_area_m2: 10000,
            overlap_area_m2: 1200,
            net_usable_area_m2: 8800,
            is_overlapping: true,
          },
        },
      ],
    };
    const vetoModel = projectComplianceReview({ turn: vetoTurn });
    assert.equal(vetoModel.verdict, 'CONFLICT');
    assert.equal(vetoModel.rigidityTier, 'HARD_VETO');
    assert.ok(vetoModel.hardVetoReasons && vetoModel.hardVetoReasons.length > 0);

    // Backend explicitly marks overlap as ADVISORY
    const advisoryTurn: AgentTurnViewModel = {
      sessionId: 'sess-auth',
      turnId: 'turn-auth-advisory',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'o1',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: {
            operation: 'intersection',
            constraint_label: '城市风貌协调区',
            rigidity_tier: 'ADVISORY',
            left_area_m2: 10000,
            overlap_area_m2: 500,
            net_usable_area_m2: 9500,
            is_overlapping: true,
          },
        },
      ],
    };
    const advisoryModel = projectComplianceReview({ turn: advisoryTurn });
    assert.equal(advisoryModel.verdict, 'CONFLICT');
    assert.equal(advisoryModel.rigidityTier, 'ADVISORY');
    assert.equal(advisoryModel.hardVetoReasons, undefined);
  });

  test('inferConstraintRigidity recognizes new hard-veto zones and avoids negation false positives', () => {
    assert.equal(inferConstraintRigidity('自然保护区核心区'), 'HARD_VETO');
    assert.equal(inferConstraintRigidity('河道行洪区'), 'HARD_VETO');
    assert.equal(inferConstraintRigidity('饮用水水源一级保护区'), 'HARD_VETO');
    assert.equal(inferConstraintRigidity('生态保护红线内不得进行开发建设'), 'HARD_VETO');
    assert.equal(inferConstraintRigidity('严禁压占饮用水水源一级保护区'), 'HARD_VETO');

    // Factual negations MUST NOT trigger HARD_VETO
    assert.notEqual(inferConstraintRigidity('未涉及生态保护红线'), 'HARD_VETO');
    assert.notEqual(inferConstraintRigidity('不压占红线'), 'HARD_VETO');
    assert.notEqual(inferConstraintRigidity('本项目不在自然保护区核心区及行洪区范围内'), 'HARD_VETO');
    assert.notEqual(inferConstraintRigidity('无饮用水水源一级保护区压占'), 'HARD_VETO');

    // Mixed factual negation + real setback conflict -> DEDUCTIBLE_SETBACK
    assert.equal(
      inferConstraintRigidity('未涉及生态保护红线，但压占京昆高速 30m 建筑控制区'),
      'DEDUCTIBLE_SETBACK',
    );
    // Mixed factual negation + real hard veto -> HARD_VETO
    assert.equal(
      inferConstraintRigidity('未涉及生态保护红线，但压占自然保护区核心区'),
      'HARD_VETO',
    );
  });

  test('binds bufferDistanceM accurately when planar ecological redline and highway buffer coexist', () => {
    // Ecological redline overlay comes FIRST (no buffer), highway 30m buffer overlay comes SECOND!
    const turn: AgentTurnViewModel = {
      sessionId: 'sess-mix',
      turnId: 'turn-mix',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'b1',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: {
            geometry_ref: 'geom_hw_line',
            distance_m: 30,
            source_evidence_id: 'ev-gwy-593',
          },
          output: {
            geometry_ref: 'geom_hw_buf_30',
            distance_m: 30,
            source_evidence_id: 'ev-gwy-593',
            constraint_subject: '高速公路',
          },
        },
        {
          kind: 'tool',
          callId: 'o_eco',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: {
            operation: 'intersection',
            left: { geometry_ref: 'geom_site' },
            right: { geometry_ref: 'geom_eco_polygon' },
          },
          output: {
            operation: 'intersection',
            constraint_label: '生态保护红线',
            rigidity_tier: 'HARD_VETO',
            left_area_m2: 12000,
            overlap_area_m2: 1500,
            is_overlapping: true,
          },
        },
        {
          kind: 'tool',
          callId: 'o_hw',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: {
            operation: 'intersection',
            left: { geometry_ref: 'geom_site' },
            right: { geometry_ref: 'geom_hw_buf_30' },
          },
          output: {
            operation: 'intersection',
            constraint_label: '京昆高速管控带',
            rigidity_tier: 'DEDUCTIBLE_SETBACK',
            left_area_m2: 12000,
            overlap_area_m2: 2400,
            is_overlapping: true,
          },
        },
      ],
    };

    const model = projectComplianceReview({ turn });
    assert.ok(model.metrics?.constraintBreakdowns);
    assert.equal(model.metrics.constraintBreakdowns.length, 2);

    const ecoRow = model.metrics.constraintBreakdowns[0];
    const hwRow = model.metrics.constraintBreakdowns[1];
    assert.equal(ecoRow.label, '生态保护红线');
    assert.equal(ecoRow.bufferDistanceM, undefined, 'Ecological redline must NOT inherit highway 30m buffer');
    assert.equal(ecoRow.rigidity, 'HARD_VETO');

    assert.equal(hwRow.label, '京昆高速管控带');
    assert.equal(hwRow.bufferDistanceM, 30, 'Highway overlay must bind to its 30m buffer');
    assert.equal(hwRow.sourceEvidenceId, 'ev-gwy-593');
    assert.equal(hwRow.rigidity, 'DEDUCTIBLE_SETBACK');
  });

  test('preserves real backend evidence_id UUIDs and falls back to cit-N only when absent', () => {
    const uuid1 = '11111111-2222-4333-8444-555555555555';
    const uuid2 = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
    const citationsWithRealIds = [
      {
        document_id: 'doc-1',
        evidence_id: uuid1,
        title: '公路安全保护条例（GWY-593）',
        excerpt: '高速公路建筑控制区不少于30米。',
        confidence: 0.95,
      },
      {
        document_id: 'doc-2',
        evidence_id: uuid2,
        title: '关于加强生态保护红线管理的通知（ZRB-2022-142）',
        excerpt: '生态保护红线内原则上禁止开发性、生产性建设活动。',
        confidence: 0.92,
      },
    ] as unknown as Citation[];

    const modelWithIds = projectComplianceReview({
      turn: { sessionId: 's', turnId: 't-ev', status: 'published', items: [] },
      citations: citationsWithRealIds,
    });
    assert.equal(modelWithIds.rules[0].evidenceId, uuid1);
    assert.equal(modelWithIds.rules[0].standardCode, 'GWY-593');
    assert.equal(modelWithIds.rules[1].evidenceId, uuid2);
    assert.equal(modelWithIds.rules[1].standardCode, 'ZRB-2022-142');

    // When backend supplies NO evidence_id anywhere, falls back to cit-1, cit-2
    const plainCitations: Citation[] = [
      { document_id: 'd1', title: 'DB5101-RIVER-2016 河道条例', excerpt: '退距 15 米', confidence: 0.9 },
      { document_id: 'd2', title: 'DB33-RIVER-2020 河道条例', excerpt: '退距 20 米', confidence: 0.88 },
    ];
    const fallbackModel = projectComplianceReview({
      turn: { sessionId: 's', turnId: 't-fallback', status: 'published', items: [] },
      citations: plainCitations,
    });
    assert.equal(fallbackModel.rules[0].evidenceId, 'cit-1');
    assert.equal(fallbackModel.rules[0].standardCode, 'DB5101-RIVER-2016');
    assert.equal(fallbackModel.rules[1].evidenceId, 'cit-2');
    assert.equal(fallbackModel.rules[1].standardCode, 'DB33-RIVER-2020');
  });

  test('preserves multiple boundaryBasisNotes and emits centerline notice when half_width_m=0', () => {
    const multiHalfWidthTurn: AgentTurnViewModel = {
      sessionId: 's',
      turnId: 't-basis-multi',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'b1',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: { distance_m: 30, half_width_m: 15 },
          output: { distance_m: 30, half_width_m: 15, effective_distance_m: 45, constraint_subject: '高速公路' },
        },
        {
          kind: 'tool',
          callId: 'b2',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: { distance_m: 20, half_width_m: 10 },
          output: { distance_m: 20, half_width_m: 10, effective_distance_m: 30, constraint_subject: '河道' },
        },
        {
          kind: 'tool',
          callId: 'o1',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: { operation: 'intersection', left_area_m2: 10000, overlap_area_m2: 1000, is_overlapping: true },
        },
      ],
    };
    const multiModel = projectComplianceReview({ turn: multiHalfWidthTurn });
    assert.equal(multiModel.metrics?.boundaryBasisNotes?.length, 2);
    assert.ok(multiModel.metrics?.boundaryBasisNote?.includes('+15 m'));
    assert.ok(multiModel.metrics?.boundaryBasisNote?.includes('+10 m'));

    // Default centerline (half_width_m=0) with buffer -> conservative centerline notice
    const defaultCenterlineTurn: AgentTurnViewModel = {
      sessionId: 's',
      turnId: 't-basis-centerline',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'b1',
          toolName: 'create_buffer',
          status: 'succeeded',
          arguments: { distance_m: 30, half_width_m: 0 },
          output: { distance_m: 30, half_width_m: 0 },
        },
        {
          kind: 'tool',
          callId: 'o1',
          toolName: 'spatial_overlay',
          status: 'succeeded',
          arguments: { operation: 'intersection' },
          output: { operation: 'intersection', left_area_m2: 10000, overlap_area_m2: 500, is_overlapping: true },
        },
      ],
    };
    const centerlineModel = projectComplianceReview({ turn: defaultCenterlineTurn });
    assert.deepEqual(centerlineModel.metrics?.boundaryBasisNotes, ['按矢量中心线起算（预审保守口径）']);
    assert.ok(centerlineModel.metrics?.boundaryBasisNote?.includes('按矢量中心线起算（预审保守口径）'));
  });
});

describe('userVectorCapabilities.exportGeoJson visibility filtering & metadata', () => {
  const SAMPLE_POLY = {
    type: 'Polygon',
    coordinates: [
      [
        [104.06, 30.66],
        [104.07, 30.66],
        [104.07, 30.67],
        [104.06, 30.67],
        [104.06, 30.66],
      ],
    ],
  };

  function makeCapabilities() {
    const view = new View({ center: [0, 0], zoom: 5, projection: 'EPSG:3857' });
    const fakeMap = {
      getView: () => view,
      addLayer: () => undefined,
      removeLayer: () => undefined,
    } as never;
    return createUserVectorCapabilities(fakeMap, () => [0, 0, 0, 0]);
  }

  test('exports visible layers by default, supports includeHidden, and falls back to all when all hidden', () => {
    const caps = makeCapabilities();
    const l1 = caps.renderGeojsonLayer({ geojson: SAMPLE_POLY, name: '[压占冲突] 压占区' });
    const l2 = caps.renderGeojsonLayer({ geojson: SAMPLE_POLY, name: '[合规净用地] 净用地' });

    caps.setVisibility({ layer_ref: l2.layer_ref, visible: false });

    // Default: only visible layer exported, with layer_name & layer_role metadata
    const visibleOnly = caps.exportGeoJson() as { features: Array<{ properties: Record<string, unknown> }> };
    assert.equal(visibleOnly.features.length, 1);
    assert.equal(visibleOnly.features[0].properties.layer_name, '[压占冲突] 压占区');
    assert.equal(visibleOnly.features[0].properties.layer_role, 'overlap_conflict');

    // includeHidden: true exports both
    const withHidden = caps.exportGeoJson(undefined, { includeHidden: true }) as {
      features: Array<{ properties: Record<string, unknown> }>;
    };
    assert.equal(withHidden.features.length, 2);

    // When ALL layers are hidden, falls back to exporting all layers
    caps.setVisibility({ layer_ref: l1.layer_ref, visible: false });
    const allHiddenFallback = caps.exportGeoJson() as {
      features: Array<{ properties: Record<string, unknown> }>;
    };
    assert.equal(allHiddenFallback.features.length, 2);
    assert.deepEqual(
      allHiddenFallback.features.map((f) => f.properties.layer_role),
      ['overlap_conflict', 'net_usable'],
    );
  });
});

describe('OpenLayersMap, KnowledgeBaseDrawer & ComplianceResultPanel helpers', () => {
  test('extractPostgisAuthoritativeArea prioritizes PostGIS area fields according to layer role', () => {
    const conflictArea = extractPostgisAuthoritativeArea(
      { overlap_area_m2: 4800.5, net_usable_area_m2: 19200, area_m2: 5000 },
      'overlap_conflict',
    );
    assert.equal(conflictArea?.fieldKey, 'overlap_area_m2');
    assert.ok(conflictArea?.formatted.includes('4,800.5 m²'));

    const netArea = extractPostgisAuthoritativeArea(
      { overlap_area_m2: 4800.5, net_usable_area_m2: 19200 },
      'net_usable',
    );
    assert.equal(netArea?.fieldKey, 'net_usable_area_m2');
    assert.ok(netArea?.formatted.includes('1.92 公顷'));

    const genericArea = extractPostgisAuthoritativeArea({ area_m2: 320.25 }, 'site');
    assert.equal(genericArea?.fieldKey, 'area_m2');
    assert.equal(genericArea?.formatted, '320.25 m²');
  });

  test('KnowledgeBaseDrawer extracts standard_code, chunk_count, and policy_chunks blocks cleanly', () => {
    const detail = {
      id: 'std:101',
      title: '公路安全保护条例',
      content: '第十一条 高速公路建筑控制区不少于30米。\n---\n第十二条 禁止在公路建筑控制区内修建建筑物。',
      metadata: {
        standard_code: 'GWY-593',
        custom_fields: { chunk_count: 14 },
      },
      file_info: { type: 'pdf', size: 1024, upload_time: '2026-01-01T00:00:00Z' },
      standard_info: { code: 'GWY-593' },
    };
    assert.equal(extractDocumentStandardCode(detail, null), 'GWY-593');
    assert.equal(extractDocumentChunkCount(detail, null), 14);
    const blocks = extractPolicyClauseBlocks(detail);
    assert.equal(blocks.length, 2);
    assert.ok(blocks[0].includes('不少于30米'));
    assert.ok(blocks[1].includes('第十二条'));
  });

  test('ComplianceResultPanel returns clear Chinese notice when exporting GeoJSON in 3D mode', () => {
    const attempt3d = resolveGeoJsonExportAttempt(
      ['ul_conflict'],
      1,
      () => ({
        schema_version: 2,
        revision: 1,
        dimension: '3d',
        ready: true,
        supported_tools: [],
        viewport: null,
        layer_tree: [],
        user_layers: [],
        available_files: [],
      }),
      () => null,
    );
    assert.equal(attempt3d.ok, false);
    if ('notice' in attempt3d) {
      assert.ok(attempt3d.notice.includes('3D'));
      assert.ok(attempt3d.notice.includes('2D'));
    }

    const attempt2dOk = resolveGeoJsonExportAttempt(
      ['ul_conflict'],
      1,
      () => ({
        schema_version: 2,
        revision: 1,
        dimension: '2d',
        ready: true,
        supported_tools: [],
        viewport: null,
        layer_tree: [],
        user_layers: [],
        available_files: [],
      }),
      () => ({ type: 'FeatureCollection', features: [{ type: 'Feature', geometry: null, properties: {} }] }),
    );
    assert.equal(attempt2dOk.ok, true);
    if ('featureCount' in attempt2dOk) {
      assert.equal(attempt2dOk.featureCount, 1);
    }
  });
});
