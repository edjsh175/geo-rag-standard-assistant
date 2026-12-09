export type VectorBasemapProvider = 'tianditu' | 'osm' | 'esri';
export type SatelliteBasemapProvider = 'tianditu' | 'esri';
export type TiandituLayerType = 'vec_w' | 'cva_w' | 'img_w';

export const VECTOR_BASEMAP_CHAIN: readonly VectorBasemapProvider[] = [
  'tianditu',
  'osm',
  'esri',
];

export const SATELLITE_BASEMAP_CHAIN: readonly SatelliteBasemapProvider[] = [
  'tianditu',
  'esri',
];

export interface BasemapFallbackOptions {
  hasTiandituToken: boolean;
  errorThreshold?: number;
}

export interface FallbackStepResult<P extends string> {
  changed: boolean;
  provider: P;
}

export interface BasemapFallbackController {
  getVectorProvider: () => VectorBasemapProvider;
  getSatelliteProvider: () => SatelliteBasemapProvider;
  recordVectorError: () => FallbackStepResult<VectorBasemapProvider>;
  recordSatelliteError: () => FallbackStepResult<SatelliteBasemapProvider>;
}

/**
 * Build a same-origin proxied Tianditu tile URL template.
 */
export function getTiandituTileUrl(layer: TiandituLayerType, tk = ''): string {
  return `/tianditu/DataServer?T=${layer}&x={x}&y={y}&l={z}&tk=${tk}`;
}

/**
 * Return the XYZ URL template for a vector basemap provider.
 */
export function getVectorBasemapUrl(
  provider: VectorBasemapProvider,
  tk = '',
): string {
  switch (provider) {
    case 'tianditu':
      return getTiandituTileUrl('vec_w', tk);
    case 'osm':
      return 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
    case 'esri':
      return 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}';
  }
}

/**
 * Return the XYZ URL template for a satellite basemap provider.
 */
export function getSatelliteBasemapUrl(
  provider: SatelliteBasemapProvider,
  tk = '',
): string {
  switch (provider) {
    case 'tianditu':
      return getTiandituTileUrl('img_w', tk);
    case 'esri':
      return 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
  }
}

/**
 * Non-same-origin basemap providers require anonymous CORS headers for Canvas/OL.
 */
export function requiresCrossOriginAnonymous(
  provider: VectorBasemapProvider | SatelliteBasemapProvider,
): boolean {
  return provider !== 'tianditu';
}

function createChainFallback<P extends string>(
  chain: readonly P[],
  startIndex: number,
  threshold: number,
) {
  let index = Math.min(Math.max(0, startIndex), chain.length - 1);
  let errorCount = 0;

  return {
    getProvider: (): P => chain[index],
    recordError: (): FallbackStepResult<P> => {
      if (index >= chain.length - 1) {
        return { changed: false, provider: chain[index] };
      }
      errorCount += 1;
      if (errorCount >= threshold) {
        index += 1;
        errorCount = 0;
        return { changed: true, provider: chain[index] };
      }
      return { changed: false, provider: chain[index] };
    },
  };
}

/**
 * Create a stateful fallback controller for 2D vector and satellite basemap chains.
 */
export function createBasemapFallbackController({
  hasTiandituToken,
  errorThreshold = 3,
}: BasemapFallbackOptions): BasemapFallbackController {
  const normalizedThreshold =
    Number.isFinite(errorThreshold) && errorThreshold > 0
      ? Math.floor(errorThreshold)
      : 3;
  const startIndex = hasTiandituToken ? 0 : 1;

  const vector = createChainFallback(
    VECTOR_BASEMAP_CHAIN,
    startIndex,
    normalizedThreshold,
  );
  const satellite = createChainFallback(
    SATELLITE_BASEMAP_CHAIN,
    startIndex,
    normalizedThreshold,
  );

  return {
    getVectorProvider: vector.getProvider,
    getSatelliteProvider: satellite.getProvider,
    recordVectorError: vector.recordError,
    recordSatelliteError: satellite.recordError,
  };
}
