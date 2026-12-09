import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';
import proj4 from 'proj4';
import { GisExecutionError } from './contracts';
import { reprojectGeoJsonGeometry } from './readVectorDataset';
import { sanitizeClauseSummary } from '../components/compliance/projectComplianceReview';

const CGCS2000_GK_CM_105E_WKT =
  'PROJCS["CGCS2000_3_Degree_GK_CM_105E",' +
  'GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",' +
  'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],' +
  'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],' +
  'PROJECTION["Gauss_Kruger"],' +
  'PARAMETER["False_Easting",500000.0],' +
  'PARAMETER["False_Northing",0.0],' +
  'PARAMETER["Central_Meridian",105.0],' +
  'PARAMETER["Scale_Factor",1.0],' +
  'PARAMETER["Latitude_Of_Origin",0.0],' +
  'UNIT["Meter",1.0]]';

const CGCS2000_GEOGCS_WKT =
  'GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",' +
  'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],' +
  'PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]]';

describe('readVectorDataset .prj auto-reprojection & adversarial guards', () => {
  test('reprojects CGCS2000 3-degree Gauss-Kruger (CM 105E) Polygon to EPSG:4326 accurately', () => {
    const shuangliuLonLat: [number, number] = [104.0018, 30.534];
    const gkProj =
      '+proj=tmerc +lat_0=0 +lon_0=105 +k=1 +x_0=500000 +y_0=0 +ellps=GRS80 +units=m +no_defs';
    const [x, y] = proj4('EPSG:4326', gkProj, shuangliuLonLat);

    const projectedPolygon = {
      type: 'Polygon',
      coordinates: [
        [
          [x, y],
          [x + 100, y],
          [x + 100, y + 100],
          [x, y + 100],
          [x, y],
        ],
      ],
    };

    const reprojected = reprojectGeoJsonGeometry(projectedPolygon, CGCS2000_GK_CM_105E_WKT);
    const ring = (reprojected.coordinates as number[][][])[0];
    assert.ok(Math.abs(ring[0][0] - shuangliuLonLat[0]) < 1e-4, `lon mismatch: ${ring[0][0]}`);
    assert.ok(Math.abs(ring[0][1] - shuangliuLonLat[1]) < 1e-4, `lat mismatch: ${ring[0][1]}`);
  });

  test('passes through geographic CGCS2000/WGS84 coordinates without distortion', () => {
    const pt = { type: 'Point', coordinates: [104.0018, 30.534] };
    const out = reprojectGeoJsonGeometry(pt, CGCS2000_GEOGCS_WKT);
    assert.deepEqual(out, pt);
  });

  test('throws UNSUPPORTED_CRS instead of silently passing through unsupported projected WKT', () => {
    const badPrj = 'PROJCS["Custom_Local",PROJECTION["Sinusoidal_Unknown_XYZ"],UNIT["Meter",1.0]]';
    const pt = { type: 'Point', coordinates: [405000, 3380000] };
    assert.throws(
      () => reprojectGeoJsonGeometry(pt, badPrj),
      (err: unknown) => err instanceof GisExecutionError && err.code === 'UNSUPPORTED_CRS',
    );
  });

  test('throws INVALID_GEOMETRY on zone-mismatched coordinates, NaN, or unprojected coords without .prj', () => {
    assert.throws(
      () => reprojectGeoJsonGeometry({ type: 'Point', coordinates: [35404300, 3380100] }, CGCS2000_GK_CM_105E_WKT),
      (err: unknown) => err instanceof GisExecutionError && err.code === 'INVALID_GEOMETRY',
    );
    assert.throws(
      () => reprojectGeoJsonGeometry({ type: 'Point', coordinates: [Number.NaN, 3380100] }, CGCS2000_GK_CM_105E_WKT),
      (err: unknown) => err instanceof GisExecutionError && err.code === 'INVALID_GEOMETRY',
    );
    assert.throws(
      () => reprojectGeoJsonGeometry({ type: 'Point', coordinates: [405000, 3380000] }, null),
      (err: unknown) => err instanceof GisExecutionError && err.code === 'INVALID_GEOMETRY',
    );
  });

  test('sanitizeClauseSummary strips HTML tags without deleting math inequalities', () => {
    const cleaned = sanitizeClauseSummary('<table><tr><td>当建筑高度 <100m 且 >24m 时，退距不少于 15m</td></tr></table>');
    assert.ok(cleaned.includes('<100m 且 >24m'), `math inequality stripped: ${cleaned}`);
    assert.ok(!cleaned.includes('<table>'));
  });
});
