import React, { useEffect, useRef, useCallback, useState } from 'react';
import 'ol/ol.css';
import Map from 'ol/Map';
import View from 'ol/View';
import TileLayer from 'ol/layer/Tile';
import VectorImageLayer from 'ol/layer/VectorImage';
import VectorSource from 'ol/source/Vector';
import XYZ from 'ol/source/XYZ';
import { unByKey } from 'ol/Observable';
import type { EventsKey } from 'ol/events';
import { fromLonLat, toLonLat, transformExtent } from 'ol/proj';
import { getArea as getSphereArea, getLength as getSphereLength } from 'ol/sphere';
import GeoJSON from 'ol/format/GeoJSON';
import { Style, Stroke, Fill } from 'ol/style';
import Feature from 'ol/Feature';
import { easeOut } from 'ol/easing';
import type MapBrowserEvent from 'ol/MapBrowserEvent';
import { X, ChevronLeft, ChevronRight, ChevronDown, ChevronUp } from 'lucide-react';
import { loadProvinceCollection } from '../lib/bootstrap';
import { glassLightStyle } from '../lib/glass';
import { getMapFitPadding, type MapLayoutMode } from '../lib/mapViewport';
import { useMapStore, INITIAL_VIEW, type ActiveRegion } from '../store/useMapStore';
import {
  classifyComplianceLayerRole,
  COMPLIANCE_ROLE_META,
  type ComplianceLayerRole,
} from '../gis/complianceLayerPresets';
import {
  createBasemapFallbackController,
  getSatelliteBasemapUrl,
  getTiandituTileUrl,
  getVectorBasemapUrl,
  requiresCrossOriginAnonymous,
  type SatelliteBasemapProvider,
  type VectorBasemapProvider,
} from '../gis/basemapFallback';
import { createBrowserGisRuntime } from '../gis/createBrowserGisRuntime';
import { registerBrowserGisRuntime } from '../gis/browserBridge';
import { GisExecutionError } from '../gis/contracts';

// ============================================================
//  OpenLayers 2D 地图引擎
//  订阅 useMapStore.activeRegion → 高亮同步 + flyTo
//  切换到 3D 前由 App 读取此引擎的视角写入 Store
// ============================================================

interface OpenLayersMapProps {
  visible: boolean;
  theme?: 'light' | 'dark';
  layoutMode?: MapLayoutMode;
  viewportWidth?: number;
  extraRightPadding?: number;
  layers: {
    admin: boolean;
    wms: boolean;
  };
  userLayers?: Array<{ layer_ref: string; visible: boolean }>;
  hideInspector?: boolean;
  onReady?: () => void;
  onAgentLayerVisibilityChange?: (layerRef: string, visible: boolean) => void;
}

// ==================== 三态样式 ====================

const TECH_ORANGE = '#f07040';
const CHINA_EXTENT_4326: [number, number, number, number] = [73, 12, 135, 54];
const OVERVIEW_ZOOM_THRESHOLD = INITIAL_VIEW.zoom + 0.75;

export const isValidRegionAdcode = (adcode: string): boolean => /^\d{6}$/.test(adcode.trim());

export interface RegionFeatureResolution {
  feature: Feature | null;
  isExactMatch: boolean;
}

export const resolveRegionFeature = (
  features: Feature[],
  adcode: string,
): RegionFeatureResolution => {
  const normalized = adcode.trim();
  const exact = features.find((item) => String(item.get('adcode') ?? '') === normalized) ?? null;
  if (exact) {
    return { feature: exact, isExactMatch: true };
  }
  if (isValidRegionAdcode(normalized)) {
    const parentAdcode = `${normalized.slice(0, 2)}0000`;
    const parent = features.find((item) => String(item.get('adcode') ?? '') === parentAdcode) ?? null;
    if (parent) {
      return { feature: parent, isExactMatch: false };
    }
  }
  return { feature: null, isExactMatch: false };
};

export const createSelectRegionHandler = (
  getFeatures: () => Feature[],
  setActiveRegion: (region: ActiveRegion | null) => void,
) => async ({ adcode, name }: { adcode: string; name: string }) => {
  const normalizedAdcode = String(adcode ?? '').trim();
  const normalizedName = String(name ?? '').trim();
  const { feature } = resolveRegionFeature(getFeatures(), normalizedAdcode);
  const hasValidFallback = isValidRegionAdcode(normalizedAdcode) && Boolean(normalizedName);
  if ((!feature && !hasValidFallback) || !normalizedName) {
    throw new GisExecutionError('UNKNOWN_REGION', `未知行政区: ${normalizedAdcode || adcode}`);
  }
  setActiveRegion({ adcode: normalizedAdcode, name: normalizedName });
  return { adcode: normalizedAdcode, name: normalizedName };
};

// 默认：极细边框，低透明填充
const DEFAULT_STYLE = new Style({
  stroke: new Stroke({ color: 'rgba(240, 112, 64, 0.25)', width: 1.2 }),
  fill: new Fill({ color: 'rgba(240, 112, 64, 0.08)' }),
});

// 悬浮：中等边框，中透明填充
const HOVER_STYLE = new Style({
  stroke: new Stroke({ color: 'rgba(240, 112, 64, 0.85)', width: 2.2 }),
  fill: new Fill({ color: 'rgba(240, 112, 64, 0.25)' }),
});

// 选中/高亮：加粗边框并模拟发光效果 (双层 Stroke)
const SELECTED_STYLE = [
  new Style({
    stroke: new Stroke({ color: 'rgba(240, 112, 64, 0.3)', width: 8 }),
  }),
  new Style({
    stroke: new Stroke({ color: 'rgba(240, 112, 64, 1.0)', width: 4 }),
    fill: new Fill({ color: 'rgba(240, 112, 64, 0.4)' }),
  })
];

const MAX_COLLAPSED_INSPECTOR_PROPS = 8;

const AUTHORITATIVE_AREA_FIELD_LABELS: Record<string, string> = {
  overlap_area_m2: '压占面积',
  net_usable_area_m2: '合规净用地',
  area_m2: '要素面积',
  site_area_m2: '地块面积',
  left_area_m2: '原始地块',
  deducted_area_m2: '扣减面积',
};

const formatAreaSquareMeters = (area: number): string => {
  if (area >= 10_000) {
    return `${(area / 10_000).toFixed(2)} 公顷 (${Math.round(area).toLocaleString('zh-CN')} m²)`;
  }
  return `${area.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} m²`;
};

const parseNumericProp = (value: unknown): number | undefined => {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return undefined;
};

export const extractPostgisAuthoritativeArea = (
  properties: Record<string, unknown>,
  role: ComplianceLayerRole,
): { formatted: string; fieldKey: string; fieldLabel: string } | undefined => {
  const priorityOrder =
    role === 'overlap_conflict'
      ? ['overlap_area_m2', 'area_m2', 'net_usable_area_m2', 'site_area_m2', 'left_area_m2', 'deducted_area_m2']
      : role === 'net_usable'
        ? ['net_usable_area_m2', 'area_m2', 'overlap_area_m2', 'site_area_m2', 'left_area_m2', 'deducted_area_m2']
        : ['overlap_area_m2', 'net_usable_area_m2', 'area_m2', 'site_area_m2', 'left_area_m2', 'deducted_area_m2'];
  for (const fieldKey of priorityOrder) {
    const num = parseNumericProp(properties[fieldKey]);
    if (num !== undefined && num >= 0) {
      return {
        formatted: formatAreaSquareMeters(num),
        fieldKey,
        fieldLabel: AUTHORITATIVE_AREA_FIELD_LABELS[fieldKey] ?? '面积',
      };
    }
  }
  return undefined;
};

export interface InspectedFeatureInfo {
  layerRef: string;
  layerName: string;
  roleLabel: string;
  accentHex: string;
  geometryType: string;
  authoritativeAreaLabel?: string;
  authoritativeAreaFieldLabel?: string;
  measurementLabel?: string;
  measurementKind?: 'area' | 'length';
  properties: Array<[string, string]>;
}

const formatFeatureMeasurement = (
  geometry: Feature['getGeometry'] extends () => infer G ? G : never,
  projection?: ReturnType<View['getProjection']>,
): { label: string; kind: 'area' | 'length' } | undefined => {
  if (!geometry) return undefined;
  const gType = geometry.getType();
  const sphereOpts = projection ? { projection } : undefined;
  if (gType === 'Polygon' || gType === 'MultiPolygon') {
    const area = getSphereArea(geometry, sphereOpts);
    if (!Number.isFinite(area) || area <= 0) return undefined;
    return { label: formatAreaSquareMeters(area), kind: 'area' };
  }
  if (gType === 'LineString' || gType === 'MultiLineString') {
    const len = getSphereLength(geometry, sphereOpts);
    if (!Number.isFinite(len) || len <= 0) return undefined;
    return {
      label: len >= 1000 ? `${(len / 1000).toFixed(2)} km` : `${len.toFixed(1)} m`,
      kind: 'length',
    };
  }
  return undefined;
};

const OpenLayersMap: React.FC<OpenLayersMapProps> = ({
  visible,
  theme = 'dark',
  layoutMode = 'standard',
  viewportWidth = typeof window === 'undefined' ? 1920 : window.innerWidth,
  extraRightPadding = 0,
  layers,
  userLayers,
  hideInspector = false,
  onReady,
  onAgentLayerVisibilityChange,
}) => {
  const mapElement = useRef<HTMLDivElement>(null);
  const mapRef = useRef<Map | null>(null);
  const provincesLayerRef = useRef<VectorImageLayer | null>(null);
  const provincesSourceRef = useRef<VectorSource | null>(null);
  const baseLayersRef = useRef<{ cartoLight?: TileLayer, cartoDark?: TileLayer, tdtCva?: TileLayer, satellite?: TileLayer }>({});
  const tdtLabelsEnabledRef = useRef(true);
  const geoJsonCache = useRef<any>(null);
  const readyNotifiedRef = useRef(false);
  const onReadyRef = useRef(onReady);
  const layoutModeRef = useRef<MapLayoutMode>(layoutMode);
  const viewportWidthRef = useRef(viewportWidth);
  const extraRightPaddingRef = useRef(extraRightPadding);
  const visibleRef = useRef(visible);

  // 交互状态
  const [inspectedFeatures, setInspectedFeatures] = useState<InspectedFeatureInfo[]>([]);
  const [inspectedIndex, setInspectedIndex] = useState(0);
  const [showAllInspectedProps, setShowAllInspectedProps] = useState(false);
  const hoveredFeatureRef = useRef<Feature | null>(null);
  const selectedFeatureRef = useRef<Feature | null>(null);
  // 防止 store 订阅与自身点击重复触发
  const suppressStoreSync = useRef(false);

  // ==================== Store 引用 ====================
  const setActiveRegion = useMapStore((s) => s.setActiveRegion);
  const setViewState = useMapStore((s) => s.setViewState);

  useEffect(() => {
    onReadyRef.current = onReady;
  }, [onReady]);

  useEffect(() => {
    layoutModeRef.current = layoutMode;
    viewportWidthRef.current = viewportWidth;
    extraRightPaddingRef.current = extraRightPadding;
    visibleRef.current = visible;
  }, [layoutMode, viewportWidth, extraRightPadding, visible]);

  const notifyReady = useCallback(() => {
    if (!readyNotifiedRef.current) {
      readyNotifiedRef.current = true;
      onReadyRef.current?.();
    }
  }, []);

  const getFitPadding = useCallback((map: Map) => {
    const [mapWidth = viewportWidthRef.current] = map.getSize() ?? [];
    return getMapFitPadding(layoutModeRef.current, mapWidth, extraRightPaddingRef.current);
  }, []);

  const flyToExtent = useCallback((extent: [number, number, number, number], maxZoom = 9) => {
    const map = mapRef.current;
    if (!map) return;

    map.getView().fit(extent, {
      duration: 800,
      padding: getFitPadding(map),
      easing: easeOut,
      maxZoom,
    });
  }, [getFitPadding]);

  const flyToOverview = useCallback(() => {
    flyToExtent(
      transformExtent(CHINA_EXTENT_4326, 'EPSG:4326', 'EPSG:3857') as [number, number, number, number],
      INITIAL_VIEW.zoom
    );
  }, [flyToExtent]);

  // ==================== 数据加载 ====================
  const loadProvincesData = useCallback(async () => {
    if (geoJsonCache.current) return geoJsonCache.current;
    try {
      const geoJson = await loadProvinceCollection();
      geoJsonCache.current = geoJson;
      return geoJson;
    } catch (error) {
      console.error('OpenLayers: 加载行政区划数据失败:', error);
      const empty = { type: 'FeatureCollection', features: [] };
      geoJsonCache.current = empty;
      return empty;
    }
  }, []);

  // ==================== flyTo：自适应 extent ====================
  const flyToFeature = useCallback((feature: Feature) => {
    const map = mapRef.current;
    if (!map) return;
    const geometry = feature.getGeometry();
    if (!geometry) return;

    const extent = geometry.getExtent();
    const width = extent[2] - extent[0];
    const height = extent[3] - extent[1];
    
    // 宽和高外扩 30% 代表视角减小一档，与 Cesium 计算强一致
    const expandedExtent = [
      extent[0] - width * 0.3,
      extent[1] - height * 0.3,
      extent[2] + width * 0.3,
      extent[3] + height * 0.3,
    ];

    flyToExtent(expandedExtent as [number, number, number, number]);
  }, [flyToExtent]);

  // ==================== 高亮同步：根据 adcode 遍历要素 ====================
  const syncHighlight = useCallback((adcode: string | null, shouldFly = true) => {
    const source = provincesSourceRef.current;
    if (!source) return;

    const { feature: targetFeature, isExactMatch } = adcode
      ? resolveRegionFeature(source.getFeatures(), adcode)
      : { feature: null, isExactMatch: false };

    let styleChanged = false;

    if (selectedFeatureRef.current && selectedFeatureRef.current !== targetFeature) {
      selectedFeatureRef.current.setStyle(DEFAULT_STYLE);
      selectedFeatureRef.current = null;
      styleChanged = true;
    }

    if (!targetFeature) {
      if (styleChanged) {
        mapRef.current?.renderSync();
      }
      return;
    }

    if (selectedFeatureRef.current !== targetFeature) {
      targetFeature.setStyle(SELECTED_STYLE);
      selectedFeatureRef.current = targetFeature;
      styleChanged = true;
    }

    if (styleChanged) {
      mapRef.current?.renderSync();
    }

    if (shouldFly) {
      const currentZoom = mapRef.current?.getView().getZoom();
      const isAtOverviewZoom = currentZoom == null || currentZoom <= OVERVIEW_ZOOM_THRESHOLD;
      if (isExactMatch || isAtOverviewZoom) {
        setTimeout(() => {
          flyToFeature(targetFeature);
        }, 10);
      }
    }
  }, [flyToFeature]);

  // ==================== 暴露读取当前视角的方法（供外部切换时调用） ====================
  /** 将当前 OL 视角快照写入全局 Store */
  const snapshotViewToStore = useCallback(() => {
    const map = mapRef.current;
    if (!map) return;

    const view = map.getView();
    const center3857 = view.getCenter();
    const zoom = view.getZoom() ?? INITIAL_VIEW.zoom;

    if (center3857) {
      const [lon, lat] = toLonLat(center3857);
      setViewState({ center: [lon, lat], zoom });
    }
  }, [setViewState]);

  // 把 snapshot 方法挂到 DOM 元素上，App 切换模式时可以调用
  useEffect(() => {
    const el = mapElement.current;
    if (el) {
      (el as any).__snapshotView = snapshotViewToStore;
    }
  }, [snapshotViewToStore]);

  // ==================== 订阅 Store: activeRegion 变化 → 高亮 + flyTo ====================
  useEffect(() => {
    const unsub = useMapStore.subscribe(
      (state, prev) => {
        // 只在 flyTrigger 真正变化时响应（避免其他 store 字段更新误触发）
        if (state.flyTrigger === prev.flyTrigger) return;
        if (!visible) return;
        if (suppressStoreSync.current) {
          suppressStoreSync.current = false;
          return;
        }

        if (state.activeRegion) {
          syncHighlight(state.activeRegion.adcode);
        } else {
          // 复位：清除高亮 + 飞回初始视角
          syncHighlight(null);
          flyToOverview();
        }
      }
    );
    return unsub;
  }, [visible, syncHighlight, flyToOverview]);

  // ==================== 从 Store 恢复视角（2D 切入时） ====================
  useEffect(() => {
    if (!visible) return;
    const map = mapRef.current;
    if (!map) return;

    // 读取 Store 中的视角参数，无动画地直接设定（视觉欺骗的关键）
    const { center, zoom } = useMapStore.getState().viewState;
    const view = map.getView();
    view.setCenter(fromLonLat(center));
    view.setZoom(zoom);

    // 刷新尺寸（从 hidden → visible 后 OL 需要重算）并确保算准后再飞向选中区
    setTimeout(() => {
      map.updateSize();
      const region = useMapStore.getState().activeRegion;
      syncHighlight(region?.adcode ?? null, false);
    }, 100);
  }, [visible, syncHighlight]);

  useEffect(() => {
    if (!visibleRef.current) return;
    const map = mapRef.current;
    if (!map) return;

    map.updateSize();
    const currentZoom = map.getView().getZoom();
    const isAtOverviewZoom = currentZoom == null || currentZoom <= OVERVIEW_ZOOM_THRESHOLD;
    if (!isAtOverviewZoom) {
      // 用户或 Agent 已聚焦到局部地块/区域时，展开或收起侧边面板不应把视角重置回全国总览
      return;
    }
    const region = useMapStore.getState().activeRegion;
    if (region) {
      syncHighlight(region.adcode, true);
    } else {
      flyToOverview();
    }
  }, [layoutMode, viewportWidth, extraRightPadding, syncHighlight, flyToOverview]);

  // ==================== 初始化地图 + 交互 ====================
  useEffect(() => {
    if (!mapElement.current) return;

    const provincesSource = new VectorSource();
    const provincesLayer = new VectorImageLayer({
      source: provincesSource,
      style: DEFAULT_STYLE,
      // 终极优化：使用 VectorImageLayer 将矢量数据预先栅格化成屏幕大小的图片
      // 并且 imageRatio 设置为 2，代表预先渲染出屏幕 2 倍大小的图层快照
      // 这样无论你怎么拖拽、缩放，由于底层只是一张图片在运动，60帧丝滑，也绝对不会出现白框
      imageRatio: 2,
    });
    provincesLayer.setProperties({ gisLayerRef: 'system:provinces', gisLayerName: '行政区划', gisLayerKind: 'business' });

    provincesSourceRef.current = provincesSource;
    provincesLayerRef.current = provincesLayer;

    const TDT_TK = (import.meta.env.VITE_TIANDITU_TK || '').trim();
    const fallbackController = createBasemapFallbackController({
      hasTiandituToken: Boolean(TDT_TK),
    });
    const initialVectorProvider = fallbackController.getVectorProvider();
    const initialSatelliteProvider = fallbackController.getSatelliteProvider();
    tdtLabelsEnabledRef.current = initialVectorProvider === 'tianditu';

    const createBasemapXyzSource = (
      url: string,
      provider: VectorBasemapProvider | SatelliteBasemapProvider,
    ) =>
      new XYZ({
        url,
        ...(requiresCrossOriginAnonymous(provider)
          ? { crossOrigin: 'anonymous' as const }
          : {}),
      });

    // Same-origin Tianditu vector base map with automatic fallback to Carto light / OSM.
    const cartoLightLayer = new TileLayer({
      source: createBasemapXyzSource(
        getVectorBasemapUrl(initialVectorProvider, TDT_TK),
        initialVectorProvider,
      ),
      preload: 4,
      visible: !layers.wms && theme === 'light',
    });
    cartoLightLayer.setProperties({ gisLayerRef: 'base:vector-light', gisLayerName: '矢量底图（浅色）', gisLayerKind: 'base' });

    // Dark mode uses .geoai-dark-basemap invert filter; light tiles invert cleanly without double inversion.
    const cartoDarkLayer = new TileLayer({
      className: 'ol-layer geoai-dark-basemap',
      source: createBasemapXyzSource(
        getVectorBasemapUrl(initialVectorProvider, TDT_TK),
        initialVectorProvider,
      ),
      preload: 4,
      visible: !layers.wms && theme === 'dark',
    });
    cartoDarkLayer.setProperties({ gisLayerRef: 'base:vector-dark', gisLayerName: '矢量底图（深色）', gisLayerKind: 'base' });

    // 天地图中文注记（仅在矢量底图使用 tianditu 时才挂载瓦片源，避免无 token 时触发 /tianditu 500）
    const tdtCvaLayer = new TileLayer({
      className: 'ol-layer geoai-tdt-labels',
      source: tdtLabelsEnabledRef.current
        ? new XYZ({
            url: getTiandituTileUrl('cva_w', TDT_TK),
          })
        : undefined,
      preload: 4,
      visible: !layers.wms && tdtLabelsEnabledRef.current,
    });
    tdtCvaLayer.setProperties({ gisLayerRef: 'base:labels', gisLayerName: '中文注记', gisLayerKind: 'annotation' });
    tdtCvaLayer.setVisible(!layers.wms && tdtLabelsEnabledRef.current);

    // 卫星影像（天地图影像优先，失败时回退 Esri World Imagery）
    const satelliteLayer = new TileLayer({
      source: createBasemapXyzSource(
        getSatelliteBasemapUrl(initialSatelliteProvider, TDT_TK),
        initialSatelliteProvider,
      ),
      preload: 4,
      visible: layers.wms,
    });
    satelliteLayer.setProperties({ gisLayerRef: 'base:satellite', gisLayerName: '卫星影像', gisLayerKind: 'base' });

    let vectorListenerKeys: EventsKey[] = [];
    let satelliteListenerKey: EventsKey | null = null;
    let tdtCvaListenerKey: EventsKey | null = null;

    const detachVectorListeners = () => {
      if (vectorListenerKeys.length > 0) {
        unByKey(vectorListenerKeys);
        vectorListenerKeys = [];
      }
    };

    const attachVectorListeners = () => {
      detachVectorListeners();
      const lightSource = cartoLightLayer.getSource();
      const darkSource = cartoDarkLayer.getSource();
      const handleVectorTileError = () => {
        const next = fallbackController.recordVectorError();
        if (!next.changed) return;

        const nextUrl = getVectorBasemapUrl(next.provider, TDT_TK);
        if (next.provider !== 'tianditu') {
          tdtLabelsEnabledRef.current = false;
          tdtCvaLayer.setVisible(false);
        }
        cartoLightLayer.setSource(createBasemapXyzSource(nextUrl, next.provider));
        cartoDarkLayer.setSource(createBasemapXyzSource(nextUrl, next.provider));
        attachVectorListeners();
      };

      if (lightSource) {
        vectorListenerKeys.push(lightSource.on('tileloaderror', handleVectorTileError));
      }
      if (darkSource && darkSource !== lightSource) {
        vectorListenerKeys.push(darkSource.on('tileloaderror', handleVectorTileError));
      }
    };

    const detachSatelliteListener = () => {
      if (satelliteListenerKey) {
        unByKey(satelliteListenerKey);
        satelliteListenerKey = null;
      }
    };

    const attachSatelliteListener = () => {
      detachSatelliteListener();
      const satSource = satelliteLayer.getSource();
      if (!satSource) return;

      satelliteListenerKey = satSource.on('tileloaderror', () => {
        const next = fallbackController.recordSatelliteError();
        if (!next.changed) return;

        const nextUrl = getSatelliteBasemapUrl(next.provider, TDT_TK);
        satelliteLayer.setSource(createBasemapXyzSource(nextUrl, next.provider));
        attachSatelliteListener();
      });
    };

    const cvaSource = tdtCvaLayer.getSource();
    if (cvaSource) {
      let cvaErrorCount = 0;
      tdtCvaListenerKey = cvaSource.on('tileloaderror', () => {
        cvaErrorCount += 1;
        if (cvaErrorCount >= 3 && tdtLabelsEnabledRef.current) {
          tdtLabelsEnabledRef.current = false;
          tdtCvaLayer.setVisible(false);
        }
      });
    }

    attachVectorListeners();
    attachSatelliteListener();

    baseLayersRef.current = { cartoLight: cartoLightLayer, cartoDark: cartoDarkLayer, tdtCva: tdtCvaLayer, satellite: satelliteLayer };

    const map = new Map({
      target: mapElement.current,
      layers: [
        cartoLightLayer,
        cartoDarkLayer,
        tdtCvaLayer,
        satelliteLayer,
        provincesLayer,
      ],
      view: new View({
        center: fromLonLat(INITIAL_VIEW.center),
        zoom: INITIAL_VIEW.zoom,
      }),
      controls: [],
    });

    mapRef.current = map;
    const syncLiveViewState = () => {
      if (!visibleRef.current) return;
      const view = map.getView();
      const center3857 = view.getCenter();
      const zoom = view.getZoom();
      if (!center3857 || zoom == null || !Number.isFinite(zoom)) return;
      const [lon, lat] = toLonLat(center3857);
      if (Number.isFinite(lon) && Number.isFinite(lat)) {
        setViewState({ center: [lon, lat], zoom });
      }
    };
    const moveEndKey = map.on('moveend', syncLiveViewState);
    const gisRuntime = createBrowserGisRuntime(
      map,
      () => getFitPadding(map),
      onAgentLayerVisibilityChange,
      createSelectRegionHandler(
        () => provincesSourceRef.current?.getFeatures() ?? [],
        setActiveRegion,
      ),
    );
    const unregisterGisRuntime = registerBrowserGisRuntime('2d', gisRuntime);

    // —————— Hover ——————
    map.on('pointermove', (evt: MapBrowserEvent<PointerEvent>) => {
      if (evt.dragging) return;

      let hit = false;
      map.forEachFeatureAtPixel(
        evt.pixel,
        (feature) => {
          if (hit) return;
          hit = true;
          const f = feature as Feature;

          if (f === selectedFeatureRef.current) return;

          if (hoveredFeatureRef.current && hoveredFeatureRef.current !== f && hoveredFeatureRef.current !== selectedFeatureRef.current) {
            hoveredFeatureRef.current.setStyle(DEFAULT_STYLE);
          }
          if (hoveredFeatureRef.current !== f) {
            f.setStyle(HOVER_STYLE);
            hoveredFeatureRef.current = f;
          }
        },
        { hitTolerance: 2, layerFilter: (l) => l === provincesLayer }
      );

      if (!hit && hoveredFeatureRef.current && hoveredFeatureRef.current !== selectedFeatureRef.current) {
        hoveredFeatureRef.current.setStyle(DEFAULT_STYLE);
        hoveredFeatureRef.current = null;
      }
      map.getTargetElement().style.cursor = hit ? 'pointer' : '';
    });

    // —————— 鼠标移出画布（即移动到上层UI上方）时，清除悬浮状态避免卡滞 ——————
    const handlePointerLeave = () => {
      if (hoveredFeatureRef.current && hoveredFeatureRef.current !== selectedFeatureRef.current) {
        hoveredFeatureRef.current.setStyle(DEFAULT_STYLE);
        hoveredFeatureRef.current = null;
        map.getTargetElement().style.cursor = '';
      }
    };
    const viewport = map.getViewport();
    viewport.addEventListener('pointerleave', handlePointerLeave);

    // —————— Click → 用户图层要素探查（收集全部重叠要素）或 行政区选中写入全局 Store ——————
    map.on('singleclick', (evt: MapBrowserEvent<PointerEvent>) => {
      const hitFeatures: InspectedFeatureInfo[] = [];
      const seenKeys = new Set<string>();
      const viewProjection = map.getView().getProjection();
      map.forEachFeatureAtPixel(
        evt.pixel,
        (feature, layer) => {
          const f = feature as Feature;
          const layerRef = String(layer?.get('gisUserLayerRef') ?? '');
          const featureRef = String(f.get('gisFeatureRef') ?? '');
          const dedupKey = featureRef ? `${layerRef}:${featureRef}` : '';
          if (dedupKey && seenKeys.has(dedupKey)) return;
          if (dedupKey) seenKeys.add(dedupKey);
          const layerName = String(layer?.get('gisUserLayerName') ?? layer?.get('gisLayerName') ?? '矢量要素');
          const role = classifyComplianceLayerRole(layerName);
          const roleMeta = COMPLIANCE_ROLE_META[role];
          const geom = f.getGeometry();
          const rawProps = f.getProperties() as Record<string, unknown>;
          const authoritativeArea = extractPostgisAuthoritativeArea(rawProps, role);
          const measurement = formatFeatureMeasurement(geom, viewProjection);
          const props = Object.entries(rawProps)
            .filter(([k, v]) => k !== 'geometry' && k !== 'gisFeatureRef' && v != null && String(v).trim() !== '')
            .map(([k, v]): [string, string] => [k, typeof v === 'object' ? JSON.stringify(v) : String(v)]);
          hitFeatures.push({
            layerRef,
            layerName,
            roleLabel: roleMeta.label,
            accentHex: roleMeta.accentHex,
            geometryType: geom?.getType() ?? 'Unknown',
            authoritativeAreaLabel: authoritativeArea?.formatted,
            authoritativeAreaFieldLabel: authoritativeArea?.fieldLabel,
            measurementLabel: measurement?.label,
            measurementKind: measurement?.kind,
            properties: props,
          });
        },
        { hitTolerance: 4, layerFilter: (l) => Boolean(l.get('gisUserLayerRef')) }
      );
      if (hitFeatures.length > 0) {
        setInspectedFeatures(hitFeatures);
        setInspectedIndex(0);
        setShowAllInspectedProps(false);
        return;
      }
      setInspectedFeatures([]);
      setInspectedIndex(0);
      setShowAllInspectedProps(false);
      if (!provincesLayer.getVisible()) return;

      let clicked = false;

      map.forEachFeatureAtPixel(
        evt.pixel,
        (feature) => {
          if (clicked) return;
          clicked = true;
          const f = feature as Feature;
          // DataV adcode 为 number，转为 string 以匹配 Store 类型
          const rawAdcode = f.get('adcode');
          const adcode = rawAdcode != null ? String(rawAdcode) : undefined;
          if (!adcode) return;

          // 从所有可能的属性字段中提取名称（DataV 优先使用 name 字段）
          const name = (
            f.get('name') ||
            f.get('region_name') ||
            f.get('NAME_ZH') ||
            f.get('province') ||
            ''
          ) as string;

          // Toggle：点击已选中 → 取消
          if (f === selectedFeatureRef.current) {
            f.setStyle(DEFAULT_STYLE);
            selectedFeatureRef.current = null;
            map.renderSync(); // 强制立刻重绘清除选中状态
            suppressStoreSync.current = true;
            flyToOverview();
            setActiveRegion(null);
            return;
          }

          // 选中：先设本地样式，再写入 Store
          if (selectedFeatureRef.current) {
            selectedFeatureRef.current.setStyle(DEFAULT_STYLE);
          }
          f.setStyle(SELECTED_STYLE);
          selectedFeatureRef.current = f;
          
          if (hoveredFeatureRef.current && hoveredFeatureRef.current !== f) {
            hoveredFeatureRef.current.setStyle(DEFAULT_STYLE);
          }
          hoveredFeatureRef.current = null;

          // 立刻同步重绘，确保将高亮效果烘焙进当前层的缓存再开始飞入动画
          map.renderSync();

          setTimeout(() => {
            flyToFeature(f);
          }, 10);

          // 阻止 store 订阅重复触发本组件
          suppressStoreSync.current = true;
          setActiveRegion({ adcode, name });
        },
        { hitTolerance: 2, layerFilter: (l) => l === provincesLayer }
      );

      if (!clicked) {
        if (selectedFeatureRef.current) {
          selectedFeatureRef.current.setStyle(DEFAULT_STYLE);
          selectedFeatureRef.current = null;
          map.renderSync();
        }
        hoveredFeatureRef.current = null;
        suppressStoreSync.current = true;
        flyToOverview();
        setActiveRegion(null);
      }
    });

    // 加载行政区划数据
    (async () => {
      const geoJson = await loadProvincesData();
      if (!geoJson || !provincesSourceRef.current) return;

      const format = new GeoJSON();
      const features = format.readFeatures(geoJson, {
        featureProjection: 'EPSG:3857',
        dataProjection: 'EPSG:4326',
      });
      provincesSourceRef.current.clear();
      provincesSourceRef.current.addFeatures(features);
      syncHighlight(useMapStore.getState().activeRegion?.adcode ?? null, false);
      notifyReady();
    })();

    return () => {
      detachVectorListeners();
      detachSatelliteListener();
      if (tdtCvaListenerKey) {
        unByKey(tdtCvaListenerKey);
        tdtCvaListenerKey = null;
      }
      unByKey(moveEndKey);
      unregisterGisRuntime();
      gisRuntime.dispose();
      viewport.removeEventListener('pointerleave', handlePointerLeave);
      map.setTarget(undefined);
    };
  }, [loadProvincesData, flyToFeature, flyToOverview, notifyReady, onAgentLayerVisibilityChange, setActiveRegion, setViewState, syncHighlight]);

  // ==================== 图层可见性 ====================
  useEffect(() => {
    if (provincesLayerRef.current) {
      provincesLayerRef.current.setVisible(layers.admin);
    }
    const { cartoLight, cartoDark, tdtCva, satellite } = baseLayersRef.current;
    if (cartoLight && cartoDark && tdtCva && satellite) {
      cartoLight.setVisible(!layers.wms && theme === 'light');
      cartoDark.setVisible(!layers.wms && theme === 'dark');
      tdtCva.setVisible(!layers.wms && tdtLabelsEnabledRef.current);
      satellite.setVisible(layers.wms);
    }
  }, [layers, theme]);

  // 清空图层、隐藏对应图层或打开知识库抽屉时自动过滤/关闭要素探查卡，防止僵尸残留
  useEffect(() => {
    if (inspectedFeatures.length === 0) return;
    if (hideInspector) {
      setInspectedFeatures([]);
      setInspectedIndex(0);
      setShowAllInspectedProps(false);
      return;
    }
    if (userLayers) {
      const visibleRefs = new Set(
        userLayers.filter((item) => item.visible).map((item) => item.layer_ref)
      );
      const remaining = inspectedFeatures.filter((item) => visibleRefs.has(item.layerRef));
      if (remaining.length !== inspectedFeatures.length) {
        setInspectedFeatures(remaining);
        setInspectedIndex((idx) => Math.min(idx, Math.max(0, remaining.length - 1)));
        setShowAllInspectedProps(false);
      }
    }
  }, [hideInspector, inspectedFeatures, userLayers]);

  const activeInspectedFeature = inspectedFeatures[inspectedIndex] ?? null;
  const visibleInspectedProps = activeInspectedFeature
    ? showAllInspectedProps
      ? activeInspectedFeature.properties
      : activeInspectedFeature.properties.slice(0, MAX_COLLAPSED_INSPECTOR_PROPS)
    : [];
  const hasOverflowInspectedProps = Boolean(
    activeInspectedFeature && activeInspectedFeature.properties.length > MAX_COLLAPSED_INSPECTOR_PROPS
  );

  return (
    <div className={visible ? 'relative w-full h-full' : 'hidden'}>
      <div ref={mapElement} className="w-full h-full" />
      {visible && !hideInspector && activeInspectedFeature && (
        <div
          data-testid="map-feature-inspector"
          className="glass-light absolute top-40 left-6 z-30 w-72 rounded-xl border border-outline p-3.5 shadow-lg pointer-events-auto"
          style={glassLightStyle}
        >
          {inspectedFeatures.length > 1 && (
            <div
              data-testid="map-feature-inspector-switcher"
              className="flex items-center justify-between gap-2 pb-2 mb-2 border-b border-outline/70 text-[11px]"
            >
              <span className="text-on-background/60">重叠要素穿透</span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  aria-label="上一要素"
                  title="上一要素"
                  onClick={() => {
                    setShowAllInspectedProps(false);
                    setInspectedIndex(
                      (idx) => (idx - 1 + inspectedFeatures.length) % inspectedFeatures.length
                    );
                  }}
                  className="w-5 h-5 rounded flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 text-on-background/70 cursor-pointer"
                >
                  <ChevronLeft className="w-3.5 h-3.5" strokeWidth={1.5} />
                </button>
                <span className="font-mono tabular-nums text-on-background/85 px-1">
                  {inspectedIndex + 1} / {inspectedFeatures.length}
                </span>
                <button
                  type="button"
                  aria-label="下一要素"
                  title="下一要素"
                  onClick={() => {
                    setShowAllInspectedProps(false);
                    setInspectedIndex((idx) => (idx + 1) % inspectedFeatures.length);
                  }}
                  className="w-5 h-5 rounded flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 text-on-background/70 cursor-pointer"
                >
                  <ChevronRight className="w-3.5 h-3.5" strokeWidth={1.5} />
                </button>
              </div>
            </div>
          )}
          <div className="flex items-start justify-between gap-2 pb-2 border-b border-outline">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: activeInspectedFeature.accentHex }}
                />
                <span className="text-xs font-medium text-on-background/60 truncate">
                  {activeInspectedFeature.roleLabel}
                </span>
              </div>
              <div className="text-xs font-semibold text-on-background mt-0.5 truncate" title={activeInspectedFeature.layerName}>
                {activeInspectedFeature.layerName}
              </div>
            </div>
            <button
              type="button"
              aria-label="关闭要素属性卡"
              onClick={() => {
                setInspectedFeatures([]);
                setInspectedIndex(0);
                setShowAllInspectedProps(false);
              }}
              className="w-6 h-6 rounded-md flex items-center justify-center bg-on-background/5 hover:bg-on-background/10 text-on-background/60 cursor-pointer shrink-0"
            >
              <X className="w-3.5 h-3.5" strokeWidth={1.5} />
            </button>
          </div>
          <div className="mt-2 space-y-1.5 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-on-background/55">几何类型</span>
              <span className="font-mono text-on-background/85">{activeInspectedFeature.geometryType}</span>
            </div>
            {activeInspectedFeature.authoritativeAreaLabel && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-primary-container font-medium shrink-0">
                  PostGIS 权威面积
                  {activeInspectedFeature.authoritativeAreaFieldLabel &&
                  activeInspectedFeature.authoritativeAreaFieldLabel !== '要素面积'
                    ? `（${activeInspectedFeature.authoritativeAreaFieldLabel}）`
                    : ''}
                </span>
                <span className="font-mono tabular-nums font-medium text-primary-container text-right">
                  {activeInspectedFeature.authoritativeAreaLabel}
                </span>
              </div>
            )}
            {activeInspectedFeature.measurementLabel && (
              <div className="flex items-center justify-between gap-2">
                <span className="text-on-background/55 shrink-0">
                  {activeInspectedFeature.measurementKind === 'length'
                    ? '前端球面估算长度'
                    : '前端球面估算面积'}
                </span>
                <span
                  className={
                    activeInspectedFeature.authoritativeAreaLabel
                      ? 'font-mono tabular-nums text-on-background/65 text-right'
                      : 'font-mono tabular-nums font-medium text-primary-container text-right'
                  }
                >
                  {activeInspectedFeature.measurementLabel}
                </span>
              </div>
            )}
            {visibleInspectedProps.length > 0 && (
              <div className="pt-1.5 mt-1.5 border-t border-outline/60 space-y-1">
                <div
                  className={
                    showAllInspectedProps
                      ? 'space-y-1 max-h-56 overflow-y-auto no-scrollbar'
                      : 'space-y-1 max-h-36 overflow-y-auto no-scrollbar'
                  }
                >
                  {visibleInspectedProps.map(([k, v]) => (
                    <div key={k} className="flex items-start justify-between gap-2">
                      <span className="text-on-background/50 shrink-0 max-w-[108px] truncate" title={k}>{k}</span>
                      <span className="text-on-background/85 text-right break-all">{v}</span>
                    </div>
                  ))}
                </div>
                {hasOverflowInspectedProps && (
                  <button
                    type="button"
                    data-testid="map-feature-inspector-toggle-props"
                    onClick={() => setShowAllInspectedProps((prev) => !prev)}
                    className="w-full pt-1 flex items-center justify-center gap-1 text-[11px] font-medium text-primary-container hover:text-primary-container/80 cursor-pointer"
                  >
                    {showAllInspectedProps ? (
                      <>
                        <span>收起</span>
                        <ChevronUp className="w-3.5 h-3.5" strokeWidth={1.5} />
                      </>
                    ) : (
                      <>
                        <span>展开全部属性 ({activeInspectedFeature.properties.length})</span>
                        <ChevronDown className="w-3.5 h-3.5" strokeWidth={1.5} />
                      </>
                    )}
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

export default OpenLayersMap;
