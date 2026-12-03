import { strict as assert } from 'node:assert';
import Feature from 'ol/Feature';
import Point from 'ol/geom/Point';
import { test } from 'vitest';

import { createFrontendExecutor } from '../src/gis/frontendExecutor';
import {
  createSelectRegionHandler,
  resolveRegionFeature,
} from '../src/components/OpenLayersMap';

test('2d executor delegates select_region to the canonical region selector', async () => {
  const calls: Array<Record<string, string>> = [];
  const executor = createFrontendExecutor({
    map: {} as never,
    capabilities: {} as never,
    snapshot: () => ({
      schema_version: 2,
      revision: 1,
      dimension: '2d',
      ready: true,
      supported_tools: ['select_region'],
      viewport: null,
      active_region: null,
      layer_tree: [],
      user_layers: [],
      available_files: [],
    }),
    selectRegion: async (region) => {
      calls.push(region);
      return region;
    },
  });

  const result = await executor.execute('run-1', 'select-1', {
    type: 'select_region',
    target: 'browser_map',
    payload: { adcode: '510000', name: '四川省' },
  });

  assert.deepEqual(result, { adcode: '510000', name: '四川省' });
  assert.deepEqual(calls, [{ adcode: '510000', name: '四川省' }]);
});

test('2d executor rejects incomplete select_region payload', async () => {
  const executor = createFrontendExecutor({
    map: {} as never,
    capabilities: {} as never,
    snapshot: () => ({
      schema_version: 2,
      revision: 1,
      dimension: '2d',
      ready: true,
      supported_tools: ['select_region'],
      viewport: null,
      active_region: null,
      layer_tree: [],
      user_layers: [],
      available_files: [],
    }),
    selectRegion: async (region) => region,
  });

  await assert.rejects(
    executor.execute('run-1', 'select-2', {
      type: 'select_region',
      target: 'browser_map',
      payload: { adcode: '510000' },
    }),
    /缺少行政区/,
  );
});

test('OpenLayers selectRegion resolves province exact match and accepts backend-resolved city/district adcodes', async () => {
  const sichuan = new Feature({
    geometry: new Point([104.06, 30.67]),
    adcode: '510000',
    name: '四川省',
  });
  const selectedRegions: Array<{ adcode: string; name: string } | null> = [];
  const selectRegion = createSelectRegionHandler(
    () => [sichuan],
    (region) => selectedRegions.push(region),
  );

  // Exact province match
  const provinceResult = await selectRegion({ adcode: '510000', name: '四川省' });
  assert.deepEqual(provinceResult, { adcode: '510000', name: '四川省' });

  // District adcode not in province GeoJSON -> accepted and resolves parent province for highlight
  const districtResult = await selectRegion({ adcode: '510116', name: '双流区' });
  assert.deepEqual(districtResult, { adcode: '510116', name: '双流区' });
  const districtResolution = resolveRegionFeature([sichuan], '510116');
  assert.equal(districtResolution.feature, sichuan);
  assert.equal(districtResolution.isExactMatch, false);

  // City adcode when province features haven't loaded yet -> still accepted
  const emptySourceHandler = createSelectRegionHandler(() => [], (region) => selectedRegions.push(region));
  const cityResult = await emptySourceHandler({ adcode: '510100', name: '成都市' });
  assert.deepEqual(cityResult, { adcode: '510100', name: '成都市' });

  assert.deepEqual(selectedRegions, [
    { adcode: '510000', name: '四川省' },
    { adcode: '510116', name: '双流区' },
    { adcode: '510100', name: '成都市' },
  ]);

  // Invalid adcode format or empty name throws UNKNOWN_REGION
  await assert.rejects(selectRegion({ adcode: 'bad-code', name: '双流区' }), /未知行政区/);
  await assert.rejects(selectRegion({ adcode: '510116', name: '   ' }), /未知行政区/);
});
