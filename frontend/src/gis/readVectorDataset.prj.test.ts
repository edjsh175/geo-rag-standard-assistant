import { strict as assert } from 'node:assert';
import { describe, test } from 'vitest';
import JSZip from 'jszip';
import proj4 from 'proj4';
import { GisExecutionError } from './contracts';
import { registerVectorDataset, resolveVectorDataset } from './fileReferenceStore';
import {
  readVectorDataset,
  reprojectGeoJsonGeometry,
  resolveShapefileEncoding,
} from './readVectorDataset';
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

/** Construct a minimal valid ESRI Shapefile Point (.shp) binary with 1 point at (lon, lat). */
function buildMinimalPointShp(lon: number, lat: number): Uint8Array {
  // File header (100 bytes) + 1 record header (8 bytes) + Point content (20 bytes) = 128 bytes
  const buf = new ArrayBuffer(128);
  const view = new DataView(buf);
  view.setInt32(0, 9994, false); // file code (big-endian)
  view.setInt32(24, 128 / 2, false); // file length in 16-bit words (big-endian)
  view.setInt32(28, 1000, true); // version (little-endian)
  view.setInt32(32, 1, true); // shape type = Point (1)
  view.setFloat64(36, lon, true); // Xmin
  view.setFloat64(44, lat, true); // Ymin
  view.setFloat64(52, lon, true); // Xmax
  view.setFloat64(60, lat, true); // Ymax
  // Record 1 header
  view.setInt32(100, 1, false); // record number (big-endian)
  view.setInt32(104, 10, false); // content length in 16-bit words (20 bytes)
  // Record 1 body
  view.setInt32(108, 1, true); // shape type = Point
  view.setFloat64(112, lon, true);
  view.setFloat64(120, lat, true);
  return new Uint8Array(buf);
}

/** Construct a minimal valid dBase III (.dbf) binary with 1 record and 1 string field `NAME` of length 16. */
function buildMinimalNameDbf(rawNameBytes: Uint8Array): Uint8Array {
  const fieldLen = 16;
  const headerLen = 32 + 32 + 1; // 65 bytes
  const recordLen = 1 + fieldLen; // 17 bytes
  const totalLen = headerLen + recordLen + 1; // + 0x1A EOF
  const bytes = new Uint8Array(totalLen);
  const view = new DataView(bytes.buffer);
  bytes[0] = 0x03; // dBase III
  view.setUint32(4, 1, true); // 1 record
  view.setUint16(8, headerLen, true);
  view.setUint16(10, recordLen, true);
  // Field descriptor at offset 32: "NAME"
  bytes.set([0x4e, 0x41, 0x4d, 0x45], 32);
  bytes[32 + 11] = 0x43; // 'C' character field
  bytes[32 + 16] = fieldLen;
  bytes[64] = 0x0d; // header terminator
  // Record 0 at offset 65
  bytes[65] = 0x20; // active record flag
  bytes.fill(0x20, 66, 66 + fieldLen);
  bytes.set(rawNameBytes.subarray(0, fieldLen), 66);
  bytes[totalLen - 1] = 0x1a; // EOF marker
  return bytes;
}

describe('fileReferenceStore Shapefile fingerprint & readVectorDataset GeoJSON/.cpg hardening', () => {
  test('Shapefile fingerprint includes .prj, .shx, and .cpg so re-uploading with .prj does not hit stale cache', async () => {
    const shpBytes = buildMinimalPointShp(104.06, 30.66);
    const dbfBytes = buildMinimalNameDbf(new TextEncoder().encode('SiteA'));

    const first = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
    ]);
    assert.deepEqual(first.parts.sort(), ['dbf', 'shp']);

    // Re-upload SAME shp + dbf, now WITH .prj -> MUST allocate a brand new file_ref!
    const withPrj = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
      new File([CGCS2000_GEOGCS_WKT], 'parcel_fp_test.prj'),
    ]);
    assert.notEqual(withPrj.file_ref, first.file_ref);
    assert.ok(withPrj.parts.includes('prj'));

    // Uploading identical shp + dbf + prj again deduplicates cleanly
    const withPrjAgain = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
      new File([CGCS2000_GEOGCS_WKT], 'parcel_fp_test.prj'),
    ]);
    assert.equal(withPrjAgain.file_ref, withPrj.file_ref);

    // Changing .prj content or adding .cpg / .shx produces distinct file_refs
    const withDifferentPrj = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
      new File([CGCS2000_GK_CM_105E_WKT], 'parcel_fp_test.prj'),
    ]);
    assert.notEqual(withDifferentPrj.file_ref, withPrj.file_ref);

    const withCpg = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
      new File([CGCS2000_GK_CM_105E_WKT], 'parcel_fp_test.prj'),
      new File(['GBK'], 'parcel_fp_test.cpg'),
    ]);
    assert.notEqual(withCpg.file_ref, withDifferentPrj.file_ref);
    assert.ok(withCpg.parts.includes('cpg'));

    const withShx = await registerVectorDataset([
      new File([shpBytes], 'parcel_fp_test.shp'),
      new File([dbfBytes], 'parcel_fp_test.dbf'),
      new File([CGCS2000_GK_CM_105E_WKT], 'parcel_fp_test.prj'),
      new File(['GBK'], 'parcel_fp_test.cpg'),
      new File([new Uint8Array([1, 2, 3, 4])], 'parcel_fp_test.shx'),
    ]);
    assert.notEqual(withShx.file_ref, withCpg.file_ref);
  });

  test('ZIP Shapefile registration extracts .cpg alongside .shp/.dbf/.prj', async () => {
    const zip = new JSZip();
    zip.file('zipped_site.shp', buildMinimalPointShp(104.06, 30.66));
    zip.file('zipped_site.dbf', buildMinimalNameDbf(new TextEncoder().encode('Demo')));
    zip.file('zipped_site.prj', CGCS2000_GEOGCS_WKT);
    zip.file('zipped_site.cpg', 'GBK');
    const zipBytes = await zip.generateAsync({ type: 'uint8array' });

    const registered = await registerVectorDataset([new File([zipBytes], 'zipped_site.zip')]);
    assert.equal(registered.format, 'shapefile');
    assert.ok(registered.parts.includes('cpg'));
    const resolved = resolveVectorDataset(registered.file_ref);
    assert.equal(resolved.format, 'shapefile');
    if (resolved.format === 'shapefile') {
      assert.ok(resolved.cpg);
      assert.equal((await resolved.cpg.text()).trim(), 'GBK');
    }
  });

  test('readVectorDataset rejects GeoJSON with unprojected planar coordinates (>180 lon or >90 lat)', async () => {
    const projectedGeoJson = new File(
      [
        JSON.stringify({
          type: 'FeatureCollection',
          features: [
            {
              type: 'Feature',
              geometry: {
                type: 'Polygon',
                coordinates: [
                  [
                    [405000, 3380000],
                    [405200, 3380000],
                    [405200, 3380200],
                    [405000, 3380200],
                    [405000, 3380000],
                  ],
                ],
              },
              properties: { name: '平面坐标地块' },
            },
          ],
        }),
      ],
      'projected_planar.geojson',
    );
    const registered = await registerVectorDataset([projectedGeoJson]);
    await assert.rejects(
      () => readVectorDataset(registered.file_ref),
      (err: unknown) =>
        err instanceof GisExecutionError &&
        err.code === 'INVALID_GEOMETRY' &&
        err.message.includes('WGS84/CGCS2000') &&
        err.message.includes('.prj'),
    );

    const outOfRangeLat = new File(
      [
        JSON.stringify({
          type: 'Feature',
          geometry: { type: 'Point', coordinates: [104.06, 95.5] },
          properties: {},
        }),
      ],
      'bad_lat.geojson',
    );
    const registeredBadLat = await registerVectorDataset([outOfRangeLat]);
    await assert.rejects(
      () => readVectorDataset(registeredBadLat.file_ref),
      (err: unknown) => err instanceof GisExecutionError && err.code === 'INVALID_GEOMETRY',
    );
  });

  test('resolveShapefileEncoding handles GBK/GB2312/GB18030/936 and falls back to utf-8', () => {
    assert.equal(resolveShapefileEncoding('GBK'), 'gbk');
    assert.equal(resolveShapefileEncoding('936'), 'gbk');
    assert.equal(resolveShapefileEncoding('CP936'), 'gbk');
    assert.equal(resolveShapefileEncoding('OEM 936'), 'gbk');
    assert.ok(['gb2312', 'gbk'].includes(resolveShapefileEncoding('GB2312')));
    assert.ok(['gb18030', 'gbk'].includes(resolveShapefileEncoding('GB18030')));
    assert.equal(resolveShapefileEncoding('UTF-8'), 'utf-8');
    assert.equal(resolveShapefileEncoding(''), 'utf-8');
    assert.equal(resolveShapefileEncoding(null), 'utf-8');
    assert.equal(resolveShapefileEncoding('UNSUPPORTED_CHARSET_XYZ'), 'utf-8');
  });

  test('readVectorDataset decodes GBK Chinese attributes in Shapefile DBF when .cpg specifies GBK', async () => {
    // "双流" encoded in GBK: 双 = CB AB, 流 = C1 F7
    const gbkShuangliu = new Uint8Array([0xcb, 0xab, 0xc1, 0xf7]);
    const shpBytes = buildMinimalPointShp(104.0018, 30.534);
    const dbfBytes = buildMinimalNameDbf(gbkShuangliu);
    const cpgFile = new File(['GBK\r\n'], 'gbk_site.cpg');

    const registered = await registerVectorDataset([
      new File([shpBytes], 'gbk_site.shp'),
      new File([dbfBytes], 'gbk_site.dbf'),
      cpgFile,
    ]);
    const parsed = await readVectorDataset(registered.file_ref);
    assert.equal(parsed.features.length, 1);
    const props = parsed.features[0].properties as Record<string, unknown>;
    assert.equal(props.NAME, '双流');
  });
});
