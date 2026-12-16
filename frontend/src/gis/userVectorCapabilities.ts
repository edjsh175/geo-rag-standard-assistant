import type OlMap from 'ol/Map';
import type VectorLayer from 'ol/layer/Vector';
import type VectorSource from 'ol/source/Vector';
import GeoJSON from 'ol/format/GeoJSON';
import type Feature from 'ol/Feature';
import type Geometry from 'ol/geom/Geometry';
import type { FeatureObservation, UserVectorLayerState, VectorStylePatch } from './contracts';
import { GisExecutionError } from './contracts';
import { readVectorDataset } from './readVectorDataset';
import { createUserVectorLayer, setUserVectorStyle, setUserVectorVisibility } from './openlayersAdapter';
import { defaultVectorStyle, mergeVectorStyle } from './styleContract';
import { classifyComplianceLayerRole, COMPLIANCE_LAYER_STYLES } from './complianceLayerPresets';

type FeatureState = { feature_ref: string; layer_ref: string; feature: Feature<Geometry> };
type RecordState = UserVectorLayerState & { layer: VectorLayer<VectorSource>; features: FeatureState[] };

export const createUserVectorCapabilities = (
  map: OlMap,
  getFitPadding: () => number[],
  readDataset = readVectorDataset,
) => {
  const records = new globalThis.Map<string, RecordState>();
  const featureIndex = new globalThis.Map<string, FeatureState>();
  const geojson = new GeoJSON();
  const summary = (record: RecordState): UserVectorLayerState => ({
    layer_ref: record.layer_ref,
    name: record.name,
    geometry_types: [...record.geometry_types],
    feature_count: record.feature_count,
    feature_refs: record.features.slice(0, 10).map((item) => item.feature_ref),
    visible: record.layer.getVisible(),
    style: structuredClone(record.style),
  });
  const get = (layerRef: string) => {
    const record = records.get(layerRef);
    if (!record) throw new GisExecutionError('UNKNOWN_USER_LAYER', `图层不存在: ${layerRef}`);
    return record;
  };
  return {
    list: () => [...records.values()].map(summary),
    async importVectorDataset(input: { file_ref: string; name?: string }) {
      const parsed = await readDataset(input.file_ref);
      const layerRef = `ul_${crypto.randomUUID()}`;
      const style = defaultVectorStyle();
      const created = createUserVectorLayer(map, parsed.features, { layerRef, name: input.name || parsed.name, style });
      const features = created.features.map((feature) => {
        const featureState: FeatureState = { feature_ref: `uf_${crypto.randomUUID()}`, layer_ref: layerRef, feature };
        feature.set('gisFeatureRef', featureState.feature_ref, true);
        featureIndex.set(featureState.feature_ref, featureState);
        return featureState;
      });
      const record: RecordState = {
        layer_ref: layerRef,
        name: input.name || parsed.name,
        geometry_types: created.geometryTypes,
        feature_count: created.featureCount,
        feature_refs: features.slice(0, 10).map((item) => item.feature_ref),
        visible: true,
        style,
        layer: created.layer,
        features,
      };
      records.set(layerRef, record);
      return summary(record);
    },
    renderGeojsonLayer(input: { geojson: Record<string, unknown>; name?: string; style?: VectorStylePatch }) {
      const raw = structuredClone(input.geojson);
      const type = String(raw.type ?? '');
      const features = type === 'FeatureCollection'
        ? Array.isArray(raw.features) ? raw.features as Array<Record<string, unknown>> : []
        : type === 'Feature'
          ? [raw]
          : [{ type: 'Feature', geometry: raw, properties: {} }];
      const layerRef = `ul_${crypto.randomUUID()}`;
      const name = input.name?.trim() || 'Spatial result';
      const role = classifyComplianceLayerRole(name);
      const baseStyle = role !== 'baseline_feature'
        ? structuredClone(COMPLIANCE_LAYER_STYLES[role])
        : defaultVectorStyle();
      const style = input.style ? mergeVectorStyle(baseStyle, input.style) : baseStyle;
      const created = createUserVectorLayer(map, features, { layerRef, name, style });
      const featureStates = created.features.map((feature) => {
        const featureState: FeatureState = { feature_ref: `uf_${crypto.randomUUID()}`, layer_ref: layerRef, feature };
        feature.set('gisFeatureRef', featureState.feature_ref, true);
        featureIndex.set(featureState.feature_ref, featureState);
        return featureState;
      });
      const record: RecordState = {
        layer_ref: layerRef,
        name,
        geometry_types: created.geometryTypes,
        feature_count: created.featureCount,
        feature_refs: featureStates.slice(0, 10).map((item) => item.feature_ref),
        visible: true,
        style,
        layer: created.layer,
        features: featureStates,
      };
      records.set(layerRef, record);
      return summary(record);
    },
    inspectFeatures(input: { layer_ref: string; offset: number; limit: number }) {
      const record = get(input.layer_ref);
      const offset = Math.max(0, Math.trunc(input.offset));
      const limit = Math.min(50, Math.max(1, Math.trunc(input.limit)));
      const features: FeatureObservation[] = record.features.slice(offset, offset + limit).map((item) => ({
        feature_ref: item.feature_ref,
        layer_ref: item.layer_ref,
        geometry_type: item.feature.getGeometry()?.getType() ?? null,
        properties: Object.fromEntries(Object.entries(item.feature.getProperties()).filter(([key]) => key !== 'geometry')),
      }));
      return { layer_ref: input.layer_ref, offset, limit, total: record.features.length, features };
    },
    getFeatureGeometry(input: { feature_ref: string }) {
      const item = featureIndex.get(input.feature_ref);
      if (!item) throw new GisExecutionError('UNKNOWN_FEATURE', `要素不存在: ${input.feature_ref}`);
      const geometry = item.feature.getGeometry();
      if (!geometry) throw new GisExecutionError('INVALID_GEOMETRY', '要素没有有效几何');
      return {
        feature_ref: item.feature_ref,
        layer_ref: item.layer_ref,
        geometry: geojson.writeGeometryObject(geometry, { featureProjection: map.getView().getProjection(), dataProjection: 'EPSG:4326' }),
        properties: Object.fromEntries(Object.entries(item.feature.getProperties()).filter(([key]) => key !== 'geometry')),
      };
    },
    setVectorStyle(input: { layer_ref: string; style: VectorStylePatch }) {
      const record = get(input.layer_ref);
      record.style = mergeVectorStyle(record.style, input.style);
      setUserVectorStyle(record.layer, record.style);
      return summary(record);
    },
    setVisibility(input: { layer_ref: string; visible: boolean }) {
      const record = get(input.layer_ref);
      setUserVectorVisibility(record.layer, input.visible);
      return { layer_ref: input.layer_ref, visible: record.layer.getVisible() };
    },
    async fit(input: { layer_ref: string }) {
      const record = get(input.layer_ref);
      const extent = record.layer.getSource()?.getExtent();
      if (!extent?.every(Number.isFinite)) throw new GisExecutionError('EMPTY_VECTOR_DATASET', '图层没有有效范围');
      await new Promise<void>((resolve, reject) => {
        map.getView().fit(extent, {
          duration: 500,
          padding: getFitPadding(),
          maxZoom: 16,
          callback: (completed) => completed ? resolve() : reject(new GisExecutionError('OPERATION_CANCELLED', '地图视图操作未完成')),
        });
      });
      return { layer_ref: input.layer_ref, feature_count: record.feature_count };
    },
    async fitLayers(layerRefs: string[]) {
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      let matched = 0;
      for (const layerRef of layerRefs) {
        const record = records.get(layerRef);
        const extent = record?.layer.getSource()?.getExtent();
        if (!extent || !extent.every(Number.isFinite)) continue;
        minX = Math.min(minX, extent[0]);
        minY = Math.min(minY, extent[1]);
        maxX = Math.max(maxX, extent[2]);
        maxY = Math.max(maxY, extent[3]);
        matched += 1;
      }
      if (matched === 0 || ![minX, minY, maxX, maxY].every(Number.isFinite)) {
        return { fitted: false };
      }
      const size = map.getSize();
      const canAnimate =
        typeof requestAnimationFrame === 'function' &&
        (typeof document === 'undefined' || !document.hidden) &&
        Boolean(size && size[0] > 0 && size[1] > 0);
      const duration = canAnimate ? 500 : 0;
      await new Promise<void>((resolve) => {
        let settled = false;
        const finish = () => {
          if (settled) return;
          settled = true;
          resolve();
        };
        const timer = duration > 0 ? setTimeout(finish, duration + 300) : null;
        try {
          map.getView().fit([minX, minY, maxX, maxY], {
            duration,
            padding: getFitPadding(),
            maxZoom: 16,
            callback: () => {
              if (timer) clearTimeout(timer);
              finish();
            },
          });
          if (duration === 0) {
            finish();
          }
        } catch {
          if (timer) clearTimeout(timer);
          finish();
        }
      });
      return { fitted: true, layer_count: matched };
    },
    exportGeoJson(
      layerRefs?: string[],
      options?: { includeHidden?: boolean },
    ): Record<string, unknown> {
      const candidateRecords =
        layerRefs && layerRefs.length > 0
          ? layerRefs
              .map((ref) => records.get(ref))
              .filter((rec): rec is RecordState => Boolean(rec))
          : [...records.values()];
      const includeHidden = options?.includeHidden === true;
      const visibleRecords = includeHidden
        ? candidateRecords
        : candidateRecords.filter((rec) => rec.layer.getVisible());
      const targetRecords =
        includeHidden || visibleRecords.length > 0 ? visibleRecords : candidateRecords;
      const projection = map.getView().getProjection();
      const exportedFeatures: Array<Record<string, unknown>> = [];
      for (const record of targetRecords) {
        const role = classifyComplianceLayerRole(record.name);
        const isVisible = record.layer.getVisible();
        for (const item of record.features) {
          const geometry = item.feature.getGeometry();
          if (!geometry) continue;
          const props = Object.fromEntries(
            Object.entries(item.feature.getProperties()).filter(
              ([key]) => key !== 'geometry' && key !== 'gisFeatureRef',
            ),
          );
          exportedFeatures.push({
            type: 'Feature',
            geometry: geojson.writeGeometryObject(geometry, {
              featureProjection: projection,
              dataProjection: 'EPSG:4326',
            }),
            properties: {
              ...props,
              layer_name: record.name,
              layer_ref: record.layer_ref,
              layer_role: role,
              layer_visible: isVisible,
              _layer_name: record.name,
              _layer_ref: record.layer_ref,
              _compliance_role: role,
            },
          });
        }
      }
      return {
        type: 'FeatureCollection',
        features: exportedFeatures,
      };
    },
    clearAll() {
      for (const record of records.values()) map.removeLayer(record.layer);
      records.clear();
      featureIndex.clear();
    },
    dispose() {
      for (const record of records.values()) map.removeLayer(record.layer);
      records.clear();
      featureIndex.clear();
    },
  };
};
