import { strict as assert } from 'node:assert';
import Feature from 'ol/Feature';
import GeometryCollection from 'ol/geom/GeometryCollection';
import LineString from 'ol/geom/LineString';
import Point from 'ol/geom/Point';
import Polygon from 'ol/geom/Polygon';
import type VectorLayer from 'ol/layer/Vector';
import type VectorSource from 'ol/source/Vector';
import type Style from 'ol/style/Style';
import View from 'ol/View';
import { describe, test } from 'vitest';

import { createFrontendExecutor } from './frontendExecutor';
import { createUserVectorCapabilities } from './userVectorCapabilities';
import { createUserVectorLayer } from './openlayersAdapter';
import { COMPLIANCE_LAYER_STYLES } from './complianceLayerPresets';
import { defaultVectorStyle } from './styleContract';
import { projectComplianceReview } from '../components/compliance/projectComplianceReview';
import type { AgentTurnViewModel } from '../components/agent/types';
import type { BrowserMapContext, UserVectorLayerState } from './contracts';

const POLY_BUFFER = {
  type: 'Polygon',
  coordinates: [
    [
      [104.059, 30.6594],
      [104.071, 30.6594],
      [104.071, 30.6604],
      [104.059, 30.6604],
      [104.059, 30.6594],
    ],
  ],
};

const POLY_CONFLICT = {
  type: 'Polygon',
  coordinates: [
    [
      [104.062, 30.6595],
      [104.066, 30.6595],
      [104.066, 30.6604],
      [104.062, 30.6604],
      [104.062, 30.6595],
    ],
  ],
};

const POLY_NET = {
  type: 'Polygon',
  coordinates: [
    [
      [104.062, 30.6604],
      [104.066, 30.6604],
      [104.066, 30.6608],
      [104.062, 30.6608],
      [104.062, 30.6604],
    ],
  ],
};

function makeExecutorHarness() {
  const view = new View({ center: [0, 0], zoom: 5, projection: 'EPSG:3857' });
  const mapLayers: unknown[] = [];
  const fakeMap = {
    getView: () => view,
    addLayer: (layer: unknown) => mapLayers.push(layer),
    removeLayer: () => undefined,
    getLayers: () => ({ getArray: () => [] }),
  } as never;

  const capabilities = createUserVectorCapabilities(fakeMap, () => [0, 0, 0, 0]);
  const snapshot = (): BrowserMapContext => ({
    schema_version: 2,
    revision: 1,
    dimension: '2d',
    ready: true,
    supported_tools: ['render_geojson_layer'],
    viewport: { center: [104.06, 30.66], zoom: 12, crs: 'EPSG:4326' },
    layer_tree: [],
    user_layers: capabilities.list(),
    available_files: [],
  });

  const executor = createFrontendExecutor({
    map: fakeMap,
    capabilities,
    snapshot,
    selectRegion: async (region) => region,
  });

  return { executor, capabilities, mapLayers };
}

describe('frontendExecutor batch render_geojson_layer', () => {
  test('renders multiple layers in order and returns aggregated refs and metadata', async () => {
    const { executor, capabilities, mapLayers } = makeExecutorHarness();

    const output = (await executor.execute('run-batch', 'call-batch-1', {
      type: 'render_geojson_layer',
      target: 'browser_map',
      payload: {
        layers: [
          {
            geojson: POLY_BUFFER,
            name: '[管控带] 30m安全退距',
            style: { stroke: { color: '#f59e0b', width: 2 } },
          },
          {
            geojson: POLY_CONFLICT,
            name: '[压占冲突] 高速退距冲突区',
            style: { stroke: { color: '#dc2626', width: 2.5 } },
          },
          {
            geojson: POLY_NET,
            name: '[合规净用地] 可用净用地',
            style: { stroke: { color: '#16a34a', width: 2 } },
          },
        ],
      },
    })) as Record<string, unknown>;

    const rendered = output.layers as UserVectorLayerState[];
    assert.equal(Array.isArray(rendered), true);
    assert.equal(rendered.length, 3);
    assert.equal(output.layer_count, 3);
    assert.deepEqual(
      rendered.map((l) => l.name),
      ['[管控带] 30m安全退距', '[压占冲突] 高速退距冲突区', '[合规净用地] 可用净用地'],
    );
    assert.deepEqual(
      output.layer_refs,
      rendered.map((l) => l.layer_ref),
    );
    assert.equal(output.layer_ref, rendered[2].layer_ref);
    assert.equal(
      output.name,
      '[管控带] 30m安全退距、[压占冲突] 高速退距冲突区、[合规净用地] 可用净用地',
    );
    assert.equal(capabilities.list().length, 3);
    assert.equal(mapLayers.length, 3);
  });

  test('preserves single-layer render_geojson_layer compatibility', async () => {
    const { executor, capabilities } = makeExecutorHarness();

    const output = (await executor.execute('run-single', 'call-single-1', {
      type: 'render_geojson_layer',
      target: 'browser_map',
      payload: {
        geojson: POLY_BUFFER,
        name: '[管控带] 单图层',
      },
    })) as Record<string, unknown>;

    assert.match(String(output.layer_ref), /^ul_/);
    assert.equal(output.name, '[管控带] 单图层');
    assert.equal(output.layers, undefined);
    assert.equal(capabilities.list().length, 1);
  });

  test('validates every batch item before rendering any layer', async () => {
    const { executor, capabilities, mapLayers } = makeExecutorHarness();

    await assert.rejects(
      () =>
        executor.execute('run-invalid', 'call-invalid-1', {
          type: 'render_geojson_layer',
          target: 'browser_map',
          payload: {
            layers: [
              { geojson: POLY_BUFFER, name: 'ok' },
              { name: 'missing-geojson' },
            ],
          },
        }),
      /缺少 geojson/,
    );
    assert.equal(capabilities.list().length, 0);
    assert.equal(mapLayers.length, 0);
  });
});

describe('projectComplianceReview multi-layer extraction', () => {
  test('extracts all layers from batch render_geojson_layer output with dedup and style fallback', () => {
    const turn: AgentTurnViewModel = {
      sessionId: 'sess-batch',
      turnId: 'turn-batch',
      status: 'published',
      items: [
        {
          kind: 'tool',
          callId: 'c-batch',
          toolName: 'render_geojson_layer',
          status: 'succeeded',
          output: {
            layer_count: 3,
            layers: [
              {
                layer_ref: 'ul_buf',
                name: '[管控带] 30m管控带',
                visible: true,
                feature_count: 1,
                style: { stroke: { color: '#eab308', width: 2, opacity: 1 } },
              },
              {
                layer_ref: 'ul_conflict',
                name: '[压占冲突] 压占区',
                visible: false,
                feature_count: 2,
              },
              {
                layer_ref: 'ul_net',
                name: '[合规净用地] 净用地',
                visible: true,
                feature_count: 1,
              },
            ],
          },
        },
      ],
    };

    // ul_buf already present in live userLayers snapshot -> must deduplicate without duplicating
    const existingSiteAndBuf: UserVectorLayerState[] = [
      {
        layer_ref: 'ul_site',
        name: '[待审地块] 拟建地块',
        geometry_types: ['Polygon'],
        feature_count: 1,
        feature_refs: ['uf_site'],
        visible: true,
        style: COMPLIANCE_LAYER_STYLES.site,
      },
      {
        layer_ref: 'ul_buf',
        name: '[管控带] 30m管控带',
        geometry_types: ['Polygon'],
        feature_count: 1,
        feature_refs: ['uf_buf'],
        visible: true,
        style: COMPLIANCE_LAYER_STYLES.buffer_zone,
      },
    ];

    const model = projectComplianceReview({
      turn,
      citations: [],
      userLayers: existingSiteAndBuf,
    });

    assert.equal(model.layers.length, 4);
    assert.deepEqual(
      model.layers.map((l) => ({
        role: l.role,
        label: l.label,
        layerRef: l.layerRef,
        visible: l.visible,
        accentHex: l.accentHex,
        featureCount: l.featureCount,
      })),
      [
        {
          role: 'site',
          label: '[待审地块] 拟建地块',
          layerRef: 'ul_site',
          visible: true,
          accentHex: COMPLIANCE_LAYER_STYLES.site.stroke.color,
          featureCount: 1,
        },
        {
          role: 'buffer_zone',
          label: '[管控带] 30m管控带',
          layerRef: 'ul_buf',
          visible: true,
          accentHex: COMPLIANCE_LAYER_STYLES.buffer_zone.stroke.color,
          featureCount: 1,
        },
        {
          role: 'overlap_conflict',
          label: '[压占冲突] 压占区',
          layerRef: 'ul_conflict',
          visible: false,
          accentHex: COMPLIANCE_LAYER_STYLES.overlap_conflict.stroke.color,
          featureCount: 2,
        },
        {
          role: 'net_usable',
          label: '[合规净用地] 净用地',
          layerRef: 'ul_net',
          visible: true,
          accentHex: COMPLIANCE_LAYER_STYLES.net_usable.stroke.color,
          featureCount: 1,
        },
      ],
    );

    // Without userLayers snapshot, custom stroke.color from batch output is preserved
    const modelFromToolOnly = projectComplianceReview({
      turn,
      citations: [],
      userLayers: [],
    });
    assert.equal(modelFromToolOnly.layers.length, 3);
    assert.equal(modelFromToolOnly.layers[0].accentHex, '#eab308');
    assert.equal(
      modelFromToolOnly.layers[1].accentHex,
      COMPLIANCE_LAYER_STYLES.overlap_conflict.stroke.color,
    );
  });
});

describe('compliance style base and GeometryCollection rendering', () => {
  test('uses compliance preset fill when partial stroke style is provided, keeping generic names on default style', async () => {
    const { executor, capabilities } = makeExecutorHarness();

    const output = (await executor.execute('run-style', 'call-style-1', {
      type: 'render_geojson_layer',
      target: 'browser_map',
      payload: {
        layers: [
          {
            geojson: POLY_BUFFER,
            name: '[管控带] 30m安全退距',
            style: { stroke: { color: '#eab308', width: 3 } },
          },
          {
            geojson: POLY_CONFLICT,
            name: '[压占冲突] 压占区',
            style: { stroke: { color: '#b91c1c' } },
          },
          {
            geojson: POLY_NET,
            name: 'Spatial result',
            style: { stroke: { color: '#334155' } },
          },
        ],
      },
    })) as Record<string, unknown>;

    const rendered = output.layers as UserVectorLayerState[];
    assert.deepEqual(rendered[0].style.fill, COMPLIANCE_LAYER_STYLES.buffer_zone.fill);
    assert.equal(rendered[0].style.stroke.color, '#eab308');
    assert.deepEqual(rendered[1].style.fill, COMPLIANCE_LAYER_STYLES.overlap_conflict.fill);
    assert.equal(rendered[1].style.stroke.color, '#b91c1c');
    assert.deepEqual(rendered[2].style.fill, defaultVectorStyle().fill);
    assert.equal(capabilities.list().length, 3);
  });

  test('renders GeometryCollection with image, stroke, and fill styles', () => {
    const view = new View({ center: [0, 0], zoom: 5, projection: 'EPSG:3857' });
    const fakeMap = {
      getView: () => view,
      addLayer: () => undefined,
    } as never;

    const created = createUserVectorLayer(
      fakeMap,
      [
        {
          type: 'Feature',
          geometry: {
            type: 'GeometryCollection',
            geometries: [
              { type: 'Point', coordinates: [104.06, 30.66] },
              { type: 'LineString', coordinates: [[104.05, 30.66], [104.07, 30.66]] },
              POLY_BUFFER,
            ],
          },
          properties: {},
        },
      ],
      {
        layerRef: 'ul_gc',
        name: '[待审地块] 混合几何',
        style: COMPLIANCE_LAYER_STYLES.site,
      },
    );

    const layer = created.layer as VectorLayer<VectorSource>;
    const styleFn = layer.getStyleFunction();
    assert.ok(styleFn);

    const gcFeature = new Feature({
      geometry: new GeometryCollection([
        new Point([0, 0]),
        new LineString([[0, 0], [1, 1]]),
        new Polygon([[[0, 0], [1, 0], [1, 1], [0, 0]]]),
      ]),
    });
    const resolvedStyle = styleFn(gcFeature, 1) as Style;
    assert.ok(resolvedStyle.getImage());
    assert.ok(resolvedStyle.getStroke());
    assert.ok(resolvedStyle.getFill());
  });
});
