import * as shapefile from 'shapefile';
import proj4 from 'proj4';
import { GisExecutionError } from './contracts';
import { resolveVectorDataset } from './fileReferenceStore';

export interface ParsedVectorDataset {
  name: string;
  features: Array<Record<string, unknown>>;
}

type CoordConverter = (coord: [number, number]) => [number, number];

const GEOJSON_GEOMETRY_TYPES = new Set([
  'Point',
  'MultiPoint',
  'LineString',
  'MultiLineString',
  'Polygon',
  'MultiPolygon',
  'GeometryCollection',
]);

const isTextDecoderSupported = (encoding: string): boolean => {
  try {
    new TextDecoder(encoding);
    return true;
  } catch {
    return false;
  }
};

export const resolveShapefileEncoding = (cpgText: string | null | undefined): string => {
  const cleaned = (cpgText ?? '').replace(/^\uFEFF/, '').trim();
  if (!cleaned) return 'utf-8';
  const compact = cleaned.toUpperCase().replace(/[\s_-]+/g, '');
  const candidates: string[] = [];
  if (compact === 'GB18030') {
    candidates.push('gb18030', 'gbk');
  } else if (compact === 'GB2312') {
    candidates.push('gb2312', 'gbk');
  } else if (
    compact === 'GBK' ||
    compact === '936' ||
    compact === 'CP936' ||
    compact === 'MS936' ||
    compact === 'OEM936' ||
    compact === 'ANSI936' ||
    compact === 'WINDOWS936'
  ) {
    candidates.push('gbk');
  } else if (compact === 'UTF8' || compact === '65001' || compact === 'CP65001') {
    candidates.push('utf-8');
  } else if (compact === 'BIG5' || compact === '950' || compact === 'CP950') {
    candidates.push('big5');
  } else if (
    compact === 'ISO88591' ||
    compact === 'LATIN1' ||
    compact === '1252' ||
    compact === 'CP1252' ||
    compact === 'WINDOWS1252'
  ) {
    candidates.push('windows-1252');
  } else {
    candidates.push(cleaned.toLowerCase());
  }
  for (const candidate of candidates) {
    if (isTextDecoderSupported(candidate)) {
      return candidate;
    }
  }
  return 'utf-8';
};

const assertValidGeoJsonLonLat = (lon: number, lat: number): void => {
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
    throw new GisExecutionError(
      'INVALID_GEOMETRY',
      'GeoJSON 坐标包含无效数值 (NaN/Infinity)，请检查矢量文件后重新上传',
    );
  }
  if (Math.abs(lon) > 180 || Math.abs(lat) > 90) {
    throw new GisExecutionError(
      'INVALID_GEOMETRY',
      `GeoJSON 坐标超出经纬度范围 [-180..180, -90..90]（检测到 [${lon}, ${lat}]，疑似未投影平面坐标），请提供 WGS84/CGCS2000 经纬度 GeoJSON 或携带 .prj 的 Shapefile`,
    );
  }
};

const validateGeoJsonCoords = (coords: unknown): void => {
  if (!Array.isArray(coords)) return;
  if (coords.length >= 2 && typeof coords[0] === 'number' && typeof coords[1] === 'number') {
    assertValidGeoJsonLonLat(coords[0], coords[1]);
    return;
  }
  for (const item of coords) {
    validateGeoJsonCoords(item);
  }
};

export const validateGeoJsonGeometryLonLat = (geometry: Record<string, unknown>): void => {
  if (geometry.type === 'GeometryCollection' && Array.isArray(geometry.geometries)) {
    for (const child of geometry.geometries) {
      if (child && typeof child === 'object' && !Array.isArray(child)) {
        validateGeoJsonGeometryLonLat(child as Record<string, unknown>);
      }
    }
    return;
  }
  if (Array.isArray(geometry.coordinates)) {
    validateGeoJsonCoords(geometry.coordinates);
  }
};

const isGeographicWkt = (wkt: string): boolean => {
  const trimmed = wkt.trim().toUpperCase();
  return trimmed.startsWith('GEOGCS[') || trimmed.startsWith('GEOGCRS[');
};

const assertValidLonLat = (lon: number, lat: number, contextHint: string): void => {
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
    throw new GisExecutionError('INVALID_GEOMETRY', `${contextHint}：坐标包含无效数值 (NaN/Infinity)`);
  }
  if (Math.abs(lon) > 180 || Math.abs(lat) > 90) {
    throw new GisExecutionError(
      'INVALID_GEOMETRY',
      `${contextHint}：经纬度超出有效范围 [-180..180, -90..90]（实际 [${lon}, ${lat}]），请检查 .prj 投影定义或带号是否匹配`,
    );
  }
};

const buildProj4Converter = (prjWkt: string | null | undefined): CoordConverter | null => {
  const trimmed = (prjWkt || '').trim();
  if (!trimmed || isGeographicWkt(trimmed)) {
    return null;
  }
  const candidates = [
    trimmed,
    trimmed.replace(/PROJECTION\["Gauss_Kruger"\]/gi, 'PROJECTION["Transverse_Mercator"]'),
  ];
  for (const candidate of candidates) {
    try {
      const converter = proj4(candidate, 'EPSG:4326');
      return (coord: [number, number]) => {
        if (!Number.isFinite(coord[0]) || !Number.isFinite(coord[1])) {
          throw new GisExecutionError('INVALID_GEOMETRY', '输入矢量坐标包含非有限数值');
        }
        let result: [number, number];
        try {
          result = converter.forward(coord) as [number, number];
        } catch (err) {
          throw new GisExecutionError(
            'INVALID_GEOMETRY',
            `坐标重投影失败: ${err instanceof Error ? err.message : String(err)}`,
          );
        }
        const [lon, lat] = result;
        assertValidLonLat(lon, lat, '坐标重投影越界');
        return [lon, lat];
      };
    } catch (err) {
      if (err instanceof GisExecutionError) throw err;
      continue;
    }
  }
  throw new GisExecutionError(
    'UNSUPPORTED_CRS',
    '无法解析该 Shapefile 的 .prj 投影坐标系定义，请先转换为标准 WGS84 / CGCS2000 坐标系后重新上传',
  );
};

const transformCoords = (coords: unknown, convert: CoordConverter | null): unknown => {
  if (!Array.isArray(coords)) return coords;
  if (coords.length >= 2 && typeof coords[0] === 'number' && typeof coords[1] === 'number') {
    if (convert) {
      const [lon, lat] = convert([coords[0], coords[1]]);
      return coords.length > 2 ? [lon, lat, ...coords.slice(2)] : [lon, lat];
    }
    assertValidLonLat(coords[0], coords[1], '矢量坐标校验失败（如为投影坐标请附带有效 .prj 文件）');
    return coords;
  }
  return coords.map((item) => transformCoords(item, convert));
};

const reprojectGeometryWithConverter = (
  geometry: Record<string, unknown>,
  convert: CoordConverter | null,
): Record<string, unknown> => {
  if (geometry.type === 'GeometryCollection' && Array.isArray(geometry.geometries)) {
    return {
      ...geometry,
      geometries: geometry.geometries.map((child) =>
        child && typeof child === 'object'
          ? reprojectGeometryWithConverter(child as Record<string, unknown>, convert)
          : child,
      ),
    };
  }
  if (!Array.isArray(geometry.coordinates)) return geometry;
  return {
    ...geometry,
    coordinates: transformCoords(geometry.coordinates, convert),
  };
};

export const reprojectGeoJsonGeometry = (
  geometry: Record<string, unknown>,
  prjWkt: string | null | undefined,
): Record<string, unknown> => {
  const convert = buildProj4Converter(prjWkt);
  return reprojectGeometryWithConverter(geometry, convert);
};

export const readVectorDataset = async (fileRef: string): Promise<ParsedVectorDataset> => {
  const dataset = resolveVectorDataset(fileRef);
  if (dataset.format === 'geojson') {
    let payload: Record<string, any>;
    try {
      payload = JSON.parse(await dataset.file.text()) as Record<string, any>;
    } catch (error) {
      throw new GisExecutionError('VECTOR_PARSE_FAILED', error instanceof Error ? error.message : 'GeoJSON 解析失败');
    }
    const features: Array<Record<string, unknown>> =
      payload.type === 'FeatureCollection' && Array.isArray(payload.features)
        ? (payload.features as Array<Record<string, unknown>>)
        : payload.type === 'Feature'
          ? [payload as Record<string, unknown>]
          : typeof payload.type === 'string' && GEOJSON_GEOMETRY_TYPES.has(payload.type)
            ? [{ type: 'Feature', geometry: payload, properties: {} }]
            : [];
    if (!features.length) throw new GisExecutionError('EMPTY_VECTOR_DATASET', '矢量数据集没有可显示要素');
    for (const feature of features) {
      const geom = feature?.geometry;
      if (geom && typeof geom === 'object' && !Array.isArray(geom)) {
        validateGeoJsonGeometryLonLat(geom as Record<string, unknown>);
      }
    }
    return { name: dataset.name, features };
  }

  const prjWkt = dataset.prj ? await dataset.prj.text() : null;
  const cpgText = dataset.cpg ? await dataset.cpg.text() : null;
  const encoding = resolveShapefileEncoding(cpgText);
  const convert = buildProj4Converter(prjWkt);
  const source = await shapefile.open(await dataset.shp.arrayBuffer(), await dataset.dbf.arrayBuffer(), { encoding });
  const features: Array<Record<string, unknown>> = [];
  while (true) {
    const result = await source.read();
    if (!result || result.done) break;
    if (result.value?.type === 'Feature' && result.value.geometry) {
      const feature = result.value as Record<string, unknown>;
      features.push({
        ...feature,
        geometry: reprojectGeometryWithConverter(feature.geometry as Record<string, unknown>, convert),
      });
    }
  }
  if (!features.length) throw new GisExecutionError('EMPTY_VECTOR_DATASET', '矢量数据集没有可显示要素');
  return { name: dataset.name, features };
};
