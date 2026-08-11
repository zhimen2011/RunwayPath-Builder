import sys
import tempfile
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.parsers.eosid_kml_parser import (
    GEOMETRY_MODE_CENTERLINE,
    GEOMETRY_MODE_KML_BOUNDARY,
    parse_eosid_kml,
)


class EosidKmlParserTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parses_single_linestring_coordinates(self):
        path = self.work_dir / "eosid.kml"
        path.write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>EOSID-A</name>
    <Placemark>
      <LineString><coordinates>
        120.000000,30.000000,0 120.010000,30.010000,0
      </coordinates></LineString>
    </Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

        parsed = parse_eosid_kml(path)

        self.assertEqual(parsed.name, "EOSID-A")
        self.assertEqual(parsed.geometry_mode, GEOMETRY_MODE_CENTERLINE)
        self.assertEqual(len(parsed.points), 2)
        self.assertAlmostEqual(parsed.points[0].lat, 30.0)
        self.assertAlmostEqual(parsed.points[0].lon, 120.0)
        self.assertFalse(parsed.has_kml_boundary)

    def test_parses_three_linestring_kml_boundaries_with_legacy_header(self):
        path = self.work_dir / "legacy_boundary.kml"
        path.write_text(
            """<?xml version="1.00" encoding="UTF-8"?>
<kml xmlns="http://earth.google.com/kml/2.0">
  <Document>
    <name>EOSID-B</name>
    <Placemark>
      <description>Weight = 79015 Temperature = 0</description>
      <LineString><coordinates>120.000000,30.000000,0 120.010000,30.000000,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <description>Left Splay</description>
      <LineString><coordinates>120.000000,30.001000,0 120.010000,30.001000,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <description>Right Splay</description>
      <LineString><coordinates>120.000000,29.999000,0 120.010000,29.999000,0</coordinates></LineString>
    </Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

        parsed = parse_eosid_kml(path)

        self.assertEqual(parsed.name, "EOSID-B")
        self.assertEqual(parsed.geometry_mode, GEOMETRY_MODE_KML_BOUNDARY)
        self.assertTrue(parsed.has_kml_boundary)
        self.assertEqual(len(parsed.points), 2)
        self.assertEqual(len(parsed.left_boundary), 2)
        self.assertEqual(len(parsed.right_boundary), 2)
        self.assertAlmostEqual(parsed.left_boundary[0].lat, 30.001)
        self.assertAlmostEqual(parsed.right_boundary[0].lat, 29.999)

    def test_rejects_unsupported_multiple_linestrings(self):
        path = self.work_dir / "bad.kml"
        path.write_text(
            """<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark><LineString><coordinates>120,30 121,31</coordinates></LineString></Placemark>
    <Placemark><LineString><coordinates>122,32 123,33</coordinates></LineString></Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "LineString"):
            parse_eosid_kml(path)

    def test_rejects_duplicate_boundary_keyword_matches(self):
        path = self.work_dir / "duplicate_left.kml"
        path.write_text(
            """<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark><description>Left Splay old</description><LineString><coordinates>120,30.001 121,30.001</coordinates></LineString></Placemark>
    <Placemark><description>Right Splay</description><LineString><coordinates>120,29.999 121,29.999</coordinates></LineString></Placemark>
    <Placemark><description>Left Splay new</description><LineString><coordinates>120,30.002 121,30.002</coordinates></LineString></Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "LineString"):
            parse_eosid_kml(path)

    def test_rejects_partial_boundary_keyword_match(self):
        path = self.work_dir / "partial_boundary.kml"
        path.write_text(
            """<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark><description>Center</description><LineString><coordinates>120,30.000 121,30.000</coordinates></LineString></Placemark>
    <Placemark><description>Unlabeled boundary</description><LineString><coordinates>120,29.999 121,29.999</coordinates></LineString></Placemark>
    <Placemark><description>Left Splay</description><LineString><coordinates>120,30.001 121,30.001</coordinates></LineString></Placemark>
  </Document>
</kml>
""",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ValueError, "LineString"):
            parse_eosid_kml(path)


    def test_shared_placemark_label_uses_geometry_to_identify_three_lines(self):
        path = self.work_dir / "shared-label.kml"
        path.write_text(
            """<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
            <Placemark><name>EOSID protection</name><MultiGeometry>
            <LineString><coordinates>120,29.999 121,29.999</coordinates></LineString>
            <LineString><coordinates>120,30.001 121,30.001</coordinates></LineString>
            <LineString><coordinates>120,30.000 121,30.000</coordinates></LineString>
            </MultiGeometry></Placemark></Document></kml>""",
            encoding="utf-8",
        )

        parsed = parse_eosid_kml(path)

        self.assertTrue(parsed.has_kml_boundary)
        self.assertAlmostEqual(parsed.points[0].lat, 30.0)
        self.assertAlmostEqual(parsed.left_boundary[0].lat, 30.001)
        self.assertAlmostEqual(parsed.right_boundary[0].lat, 29.999)


if __name__ == "__main__":
    unittest.main()
