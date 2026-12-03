import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';

import {
  VECTOR_BASEMAP_CHAIN,
  SATELLITE_BASEMAP_CHAIN,
  createBasemapFallbackController,
  getSatelliteBasemapUrl,
  getTiandituTileUrl,
  getVectorBasemapUrl,
  requiresCrossOriginAnonymous,
} from './basemapFallback';

describe('basemapFallback', () => {
  test('exports expected provider fallback chains', () => {
    assert.deepEqual(VECTOR_BASEMAP_CHAIN, ['tianditu', 'carto', 'osm']);
    assert.deepEqual(SATELLITE_BASEMAP_CHAIN, ['tianditu', 'esri']);
  });

  test('generates expected URLs and CORS flags for all providers', () => {
    assert.equal(
      getTiandituTileUrl('vec_w', 'demo-tk'),
      '/tianditu/DataServer?T=vec_w&x={x}&y={y}&l={z}&tk=demo-tk',
    );
    assert.equal(
      getTiandituTileUrl('cva_w', 'demo-tk'),
      '/tianditu/DataServer?T=cva_w&x={x}&y={y}&l={z}&tk=demo-tk',
    );
    assert.equal(
      getTiandituTileUrl('img_w', 'demo-tk'),
      '/tianditu/DataServer?T=img_w&x={x}&y={y}&l={z}&tk=demo-tk',
    );

    assert.equal(
      getVectorBasemapUrl('tianditu', 'demo-tk'),
      '/tianditu/DataServer?T=vec_w&x={x}&y={y}&l={z}&tk=demo-tk',
    );
    assert.equal(
      getVectorBasemapUrl('carto'),
      'https://{a-c}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png',
    );
    assert.equal(
      getVectorBasemapUrl('osm'),
      'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    );

    assert.equal(
      getSatelliteBasemapUrl('tianditu', 'demo-tk'),
      '/tianditu/DataServer?T=img_w&x={x}&y={y}&l={z}&tk=demo-tk',
    );
    assert.equal(
      getSatelliteBasemapUrl('esri'),
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    );

    assert.equal(requiresCrossOriginAnonymous('tianditu'), false);
    assert.equal(requiresCrossOriginAnonymous('carto'), true);
    assert.equal(requiresCrossOriginAnonymous('osm'), true);
    assert.equal(requiresCrossOriginAnonymous('esri'), true);
  });

  test('starts immediately at carto / esri when TDT_TK is missing', () => {
    const controller = createBasemapFallbackController({
      hasTiandituToken: false,
      errorThreshold: 3,
    });

    assert.equal(controller.getVectorProvider(), 'carto');
    assert.equal(controller.getSatelliteProvider(), 'esri');

    // Satellite is already at terminal provider esri and stays stable.
    assert.deepEqual(controller.recordSatelliteError(), {
      changed: false,
      provider: 'esri',
    });

    // Vector advances from carto -> osm once threshold is reached.
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'carto',
    });
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'carto',
    });
    assert.deepEqual(controller.recordVectorError(), {
      changed: true,
      provider: 'osm',
    });
    assert.equal(controller.getVectorProvider(), 'osm');
  });

  test('advances vector chain tianditu -> carto -> osm at errorThreshold and stays stable at terminal provider', () => {
    const controller = createBasemapFallbackController({
      hasTiandituToken: true,
      errorThreshold: 3,
    });

    assert.equal(controller.getVectorProvider(), 'tianditu');

    // Below threshold on tianditu
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'tianditu',
    });
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'tianditu',
    });
    // Threshold reached -> carto
    assert.deepEqual(controller.recordVectorError(), {
      changed: true,
      provider: 'carto',
    });
    assert.equal(controller.getVectorProvider(), 'carto');

    // Below threshold on carto
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'carto',
    });
    assert.deepEqual(controller.recordVectorError(), {
      changed: false,
      provider: 'carto',
    });
    // Threshold reached -> osm
    assert.deepEqual(controller.recordVectorError(), {
      changed: true,
      provider: 'osm',
    });
    assert.equal(controller.getVectorProvider(), 'osm');

    // Terminal provider stability (no-op, no wrap-around)
    for (let i = 0; i < 6; i += 1) {
      assert.deepEqual(controller.recordVectorError(), {
        changed: false,
        provider: 'osm',
      });
    }
    assert.equal(controller.getVectorProvider(), 'osm');
  });

  test('advances satellite chain tianditu -> esri at errorThreshold and stays stable at terminal provider', () => {
    const controller = createBasemapFallbackController({
      hasTiandituToken: true,
      errorThreshold: 3,
    });

    assert.equal(controller.getSatelliteProvider(), 'tianditu');

    assert.deepEqual(controller.recordSatelliteError(), {
      changed: false,
      provider: 'tianditu',
    });
    assert.deepEqual(controller.recordSatelliteError(), {
      changed: false,
      provider: 'tianditu',
    });
    assert.deepEqual(controller.recordSatelliteError(), {
      changed: true,
      provider: 'esri',
    });
    assert.equal(controller.getSatelliteProvider(), 'esri');

    // Terminal provider stability
    for (let i = 0; i < 5; i += 1) {
      assert.deepEqual(controller.recordSatelliteError(), {
        changed: false,
        provider: 'esri',
      });
    }
    assert.equal(controller.getSatelliteProvider(), 'esri');
  });
});
