import type OlMap from 'ol/Map';
import LayerGroup from 'ol/layer/Group';
import type BaseLayer from 'ol/layer/Base';
import { fromLonLat } from 'ol/proj';
import type { BrowserMapAction, BrowserMapContext } from './contracts';
import { GisExecutionError } from './contracts';

const canonical = (value: unknown): string => {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value as Record<string, unknown>).sort().map((key) => `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
};

export const createFrontendExecutor = ({
  map,
  capabilities,
  snapshot,
  onLayerVisibilityChange,
  selectRegion,
}: {
  map: OlMap;
  capabilities: ReturnType<typeof import('./userVectorCapabilities').createUserVectorCapabilities>;
  snapshot: () => BrowserMapContext;
  onLayerVisibilityChange?: (layerRef: string, visible: boolean) => void;
  selectRegion: (region: { adcode: string; name: string }) => Promise<Record<string, unknown>>;
}) => {
  const calls = new globalThis.Map<string, { signature: string; promise: Promise<Record<string, unknown>> }>();
  let queue = Promise.resolve();
  return {
    execute(runId: string, toolCallId: string, action: BrowserMapAction) {
      if (!runId || !toolCallId) return Promise.reject(new GisExecutionError('INVALID_TOOL_CALL', '缺少调用标识'));
      const signature = `${action.type}:${canonical(action.payload ?? {})}`;
      const key = `${runId}:${toolCallId}`;
      const known = calls.get(key);
      if (known) {
        if (known.signature !== signature) return Promise.reject(new GisExecutionError('TOOL_CALL_CONFLICT', '同一 tool_call_id 的参数发生冲突'));
        return known.promise;
      }
      const payload = structuredClone(action.payload ?? {});
      const promise = queue.then(async () => {
        const findLayer = (layerRef: string): BaseLayer | null => {
          const walk = (layers: BaseLayer[]): BaseLayer | null => {
            for (const layer of layers) {
              const ref = String(layer.get('gisLayerRef') ?? layer.get('gisUserLayerRef') ?? '');
              if (ref === layerRef) return layer;
              if (layer instanceof LayerGroup) {
                const found = walk(layer.getLayers().getArray());
                if (found) return found;
              }
            }
            return null;
          };
          return walk(map.getLayers().getArray());
        };
        switch (action.type) {
          case 'import_vector_dataset':
            return capabilities.importVectorDataset({ file_ref: String(payload.file_ref ?? ''), name: typeof payload.name === 'string' ? payload.name : undefined });
          case 'render_geojson_layer': {
            if (Array.isArray(payload.layers) && payload.layers.length > 0) {
              const specs = payload.layers as Array<Record<string, unknown>>;
              for (const item of specs) {
                if (!item || typeof item !== 'object' || Array.isArray(item)) {
                  throw new GisExecutionError('INVALID_TOOL_CALL', 'layers 项无效');
                }
                if (!item.geojson) {
                  throw new GisExecutionError('INVALID_TOOL_CALL', '缺少 geojson');
                }
                if (typeof item.geojson !== 'object' || Array.isArray(item.geojson)) {
                  throw new GisExecutionError('INVALID_TOOL_CALL', 'geojson 类型无效');
                }
              }
              const rendered = specs.map((item) =>
                capabilities.renderGeojsonLayer({
                  geojson: item.geojson as Record<string, unknown>,
                  name: typeof item.name === 'string' ? item.name : undefined,
                  style: item.style ? (item.style as never) : undefined,
                }),
              );
              const layerRefs = rendered.map((l) => l.layer_ref);
              if (payload.fit !== false && typeof capabilities.fitLayers === 'function') {
                await capabilities.fitLayers(layerRefs).catch(() => undefined);
              }
              return {
                layers: rendered,
                layer_refs: layerRefs,
                layer_count: rendered.length,
                layer_ref: rendered[rendered.length - 1]?.layer_ref,
                name: rendered.map((l) => l.name).join('、'),
              };
            }
            if (!payload.geojson) throw new GisExecutionError('INVALID_TOOL_CALL', '缺少 geojson');
            if (typeof payload.geojson !== 'object') throw new GisExecutionError('INVALID_TOOL_CALL', 'geojson 类型无效');
            const singleRendered = capabilities.renderGeojsonLayer({ geojson: payload.geojson as any, name: typeof payload.name === 'string' ? payload.name : undefined, style: payload.style ? payload.style as never : undefined });
            if (payload.fit !== false && typeof capabilities.fitLayers === 'function') {
              await capabilities.fitLayers([singleRendered.layer_ref]).catch(() => undefined);
            }
            return singleRendered;
          }
          case 'set_layer_visibility':
          {
            const layerRef = String(payload.layer_ref ?? '');
            const layer = findLayer(layerRef);
            if (!layer) throw new GisExecutionError('UNKNOWN_LAYER', `图层不存在: ${layerRef}`);
            layer.setVisible(Boolean(payload.visible));
            onLayerVisibilityChange?.(layerRef, layer.getVisible());
            return { layer_ref: layerRef, visible: layer.getVisible() };
          }
          case 'set_vector_style':
            if (!payload.style || typeof payload.style !== 'object') throw new GisExecutionError('INVALID_TOOL_CALL', '缺少 style');
            return capabilities.setVectorStyle({ layer_ref: String(payload.layer_ref ?? ''), style: payload.style as never });
          case 'fit_vector_layer':
            return capabilities.fit({ layer_ref: String(payload.layer_ref ?? '') });
          case 'inspect_layer_features':
            return capabilities.inspectFeatures({
              layer_ref: String(payload.layer_ref ?? ''),
              offset: Number(payload.offset ?? 0),
              limit: Number(payload.limit ?? 20),
            });
          case 'get_feature_geometry':
            return capabilities.getFeatureGeometry({ feature_ref: String(payload.feature_ref ?? '') });
          case 'locate_map': {
            const longitude = Number(payload.longitude);
            const latitude = Number(payload.latitude);
            const zoom = Number(payload.zoom ?? map.getView().getZoom() ?? 10);
            if (
              !Number.isFinite(longitude) ||
              !Number.isFinite(latitude) ||
              !Number.isFinite(zoom) ||
              longitude < -180 ||
              longitude > 180 ||
              latitude < -90 ||
              latitude > 90
            ) {
              throw new GisExecutionError('INVALID_TOOL_CALL', '定位参数无效：经纬度超出有效范围 [-180..180, -90..90]');
            }
            await new Promise<void>((resolve, reject) => {
              map.getView().animate(
                { center: fromLonLat([longitude, latitude]), zoom, duration: 500 },
                (completed) => completed ? resolve() : reject(new GisExecutionError('OPERATION_CANCELLED', '地图视图操作未完成')),
              );
            });
            return { center: [longitude, latitude], zoom };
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
            throw new GisExecutionError('UNSUPPORTED_TOOL', `不支持的 GIS 工具: ${action.type}`);
        }
      });
      calls.set(key, { signature, promise });
      queue = promise.then(() => undefined, () => undefined);
      return promise;
    },
    snapshot,
  };
};
