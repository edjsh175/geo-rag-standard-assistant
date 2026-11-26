/**
 * 3D Cesium Browser GIS Runtime (Frozen Boundary per PRD v1.0)
 *
 * Scope boundary:
 * - Kept as a secondary 3D globe preview channel supporting only `locate_map`,
 *   `select_region`, and `set_layer_visibility`.
 * - Site-selection compliance workflows (vector import, GeoJSON result rendering,
 *   style updates, feature inspection) remain exclusively on the 2D OpenLayers path.
 */
import type { BrowserMapAction, BrowserMapContext } from './contracts';
import { GisExecutionError } from './contracts';
import { useMapStore } from '../store/useMapStore';

export interface CesiumRuntimeState {
  ready: boolean;
  center: [number, number];
  zoom: number;
  adminVisible: boolean;
  satelliteVisible: boolean;
  regionSelectionReady: boolean;
}

export const createCesiumGisRuntime = ({
  readState,
  locateMap,
  setLayerVisibility,
  selectRegion,
}: {
  readState: () => CesiumRuntimeState;
  locateMap: (input: { longitude: number; latitude: number; zoom?: number }) => Promise<Record<string, unknown>>;
  setLayerVisibility: (layerRef: string, visible: boolean) => Promise<Record<string, unknown>>;
  selectRegion: (region: { adcode: string; name: string }) => Promise<Record<string, unknown>>;
}) => {
  let revision = 0;
  let signature = '';

  const snapshot = (): BrowserMapContext => {
    const state = readState();
    const context = {
      schema_version: 2 as const,
      dimension: '3d' as const,
      ready: state.ready,
      supported_tools: state.regionSelectionReady
        ? ['locate_map', 'select_region', 'set_layer_visibility']
        : ['locate_map', 'set_layer_visibility'],
      viewport: {
        center: state.center,
        zoom: state.zoom,
        crs: 'EPSG:4326' as const,
      },
      active_region: useMapStore.getState().activeRegion ? { ...useMapStore.getState().activeRegion! } : null,
      layer_tree: [
        {
          layer_ref: 'system:provinces',
          name: '行政区划',
          kind: 'business' as const,
          visible: state.adminVisible,
          opacity: 1,
        },
        {
          layer_ref: 'base:vector',
          name: '矢量底图',
          kind: 'base' as const,
          visible: !state.satelliteVisible,
          opacity: 1,
        },
        {
          layer_ref: 'base:satellite',
          name: '卫星影像',
          kind: 'base' as const,
          visible: state.satelliteVisible,
          opacity: 1,
        },
      ],
      user_layers: [],
      available_files: [],
    };
    const next = JSON.stringify(context);
    if (next !== signature) {
      revision += 1;
      signature = next;
    }
    return { ...context, revision };
  };

  return {
    snapshot,
    async execute(_runId: string, _toolCallId: string, action: BrowserMapAction) {
      const payload = action.payload ?? {};
      switch (action.type) {
        case 'locate_map': {
          const longitude = Number(payload.longitude);
          const latitude = Number(payload.latitude);
          const zoom = payload.zoom == null ? undefined : Number(payload.zoom);
          if (
            !Number.isFinite(longitude) || !Number.isFinite(latitude) ||
            longitude < -180 || longitude > 180 || latitude < -90 || latitude > 90 ||
            (zoom != null && !Number.isFinite(zoom))
          ) {
            throw new GisExecutionError('INVALID_TOOL_CALL', '定位参数无效');
          }
          return locateMap({ longitude, latitude, zoom });
        }
        case 'set_layer_visibility': {
          const layerRef = String(payload.layer_ref ?? '');
          if (!['system:provinces', 'base:vector', 'base:satellite'].includes(layerRef)) {
            throw new GisExecutionError('UNKNOWN_LAYER', `图层不存在: ${layerRef}`);
          }
          return setLayerVisibility(layerRef, Boolean(payload.visible));
        }
        case 'select_region': {
          const adcode = String(payload.adcode ?? '').trim();
          const name = String(payload.name ?? '').trim();
          if (!adcode || !name) {
            throw new GisExecutionError('INVALID_TOOL_CALL', '缺少行政区 adcode 或 name');
          }
          return selectRegion({ adcode, name });
        }
        default:
          throw new GisExecutionError('UNSUPPORTED_TOOL', `不支持的 3D GIS 工具: ${action.type}`);
      }
    },
  };
};
