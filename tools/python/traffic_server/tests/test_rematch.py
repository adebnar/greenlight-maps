import json
import os
import tempfile
import unittest

from traffic_server import incident_roads, matcher, mndot, rematch, roads_index, storage

# One eastbound corridor along a road of four points, with a station on every node.
NODES = [(45.0, -93.30), (45.0, -93.29), (45.0, -93.28), (45.0, -93.27)]


def corridors(stations=("S1", "S2", "S3", "S4")):
    nodes = [
        mndot.Node(f"n{i}", "Station", stations[i] if i < len(stations) else None, lat, lon, 60.0, True)
        for i, (lat, lon) in enumerate(NODES)
    ]
    return [mndot.Corridor("I-94", "EB", nodes)]


# Far from the corridor: a motorway, as every export of a region with motorways has one.
ELSEWHERE = [(46.0, -94.30), (46.0, -94.29)]


def roads():
    return [matcher.Road(7, True, "trunk", False, "I 94", list(NODES)),
            matcher.Road(8, True, "motorway", False, "I 35", list(ELSEWHERE))]


def roads_elsewhere():
    """Both classes, none near the corridor: nothing matches."""
    return [matcher.Road(9, True, "trunk", False, "MN 7", list(ELSEWHERE)),
            matcher.Road(8, True, "motorway", False, "I 35", list(ELSEWHERE))]


def name(version, region):
    return f"match/{version}/{region}.match.json"


def index_name(version, region):
    return roads_index.name(version, region)


def geometry_name(version, region):
    return incident_roads.name(version, region)


def with_roads(store, version, region):
    return rematch.with_roads(matcher.from_json(store.objects[name(version, region)].decode()))


class Calls:
    """Stands for the download and the export of the roads."""

    def __init__(self, result=None, error=None):
        self.calls = []
        self._result, self._error = result if result is not None else roads(), error

    def __call__(self, version, region):
        self.calls.append((version, region))
        if self._error:
            raise self._error
        return self._result


class NodeTest(unittest.TestCase):
    def test_fixture_matches(self):
        # The tests below are about nothing if the matcher finds no road here.
        matching = matcher.match(corridors(), roads(), matcher.Params())
        self.assertGreaterEqual(rematch.with_roads(matching), 3)


class RegionsTest(unittest.TestCase):
    def test_regions_are_those_of_the_newest_version(self):
        store = storage.MemoryStore()
        for n in (name(261001, "A"), name(261001, "Old"), name(261110, "A"), name(261110, "B C"), "state/samples.json"):
            store.objects[n] = b"{}"
        self.assertEqual(rematch.served_regions(store), ["A", "B C"])

    def test_no_regions(self):
        self.assertEqual(rematch.served_regions(storage.MemoryStore()), [])


class RematchTest(unittest.TestCase):
    def test_new_version_is_matched_and_uploaded(self):
        store, roads_of = storage.MemoryStore(), Calls()
        results = rematch.rematch(261201, ["R"], corridors(), roads_of, store)
        self.assertEqual([(r.region, r.action) for r in results], [("R", rematch.UPLOADED)])
        self.assertEqual(roads_of.calls, [(261201, "R")])
        self.assertGreaterEqual(with_roads(store, 261201, "R"), 3)
        self.assertEqual(store.metadata[name(261201, "R")][0], "application/json")

    def test_same_matching_is_not_uploaded_again(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        results = rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(results[0].action, rematch.UNCHANGED)
        self.assertEqual(store.writes, [name(261201, "R"), index_name(261201, "R"), geometry_name(261201, "R")])

    def test_new_version_uploads_the_index(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(store.writes, [name(261201, "R"), index_name(261201, "R"), geometry_name(261201, "R")])
        self.assertEqual(store.objects[index_name(261201, "R")], roads_index.build(roads()))
        self.assertEqual(store.metadata[index_name(261201, "R")], ("application/json", "no-store"))

    def test_second_run_writes_neither(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(len(store.writes), 3)

    def test_changed_index_is_uploaded_alone(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        store.objects[index_name(261201, "R")] = b"old"
        results = rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(results[0].action, rematch.UNCHANGED)
        self.assertEqual(store.writes[3:], [index_name(261201, "R")])

    def test_new_version_uploads_the_incident_roads(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(store.objects[geometry_name(261201, "R")], incident_roads.build(roads()))
        self.assertEqual(store.metadata[geometry_name(261201, "R")], ("application/gzip", "no-store"))
        self.assertEqual(incident_roads.parse(store.objects[geometry_name(261201, "R")]).fids, [7, 8])

    def test_changed_incident_roads_are_uploaded_alone(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        store.objects[geometry_name(261201, "R")] = b"old"
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(store.writes[3:], [geometry_name(261201, "R")])

    def test_refused_matching_still_writes_the_incident_roads(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        store.objects.pop(geometry_name(261201, "R"))
        results = rematch.rematch(261201, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.REFUSED)
        self.assertEqual(store.objects[geometry_name(261201, "R")], incident_roads.build(roads_elsewhere()))

    def test_the_manifest_does_not_list_the_incident_roads(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        rematch.update_manifest(store)
        self.assertEqual(json.loads(store.objects[roads_index.MANIFEST_NAME])["regions"], [[261201, "R"]])

    def test_failed_index_write_is_a_failure(self):
        class Broken(storage.MemoryStore):
            def write(self, name, *args):
                if name.startswith("roads/"):
                    raise OSError("denied")
                super().write(name, *args)

        results = rematch.rematch(261201, ["R"], corridors(), Calls(), Broken())
        self.assertEqual(results[0].action, rematch.FAILED)
        self.assertIn("denied", results[0].detail)

    def test_refused_matching_still_writes_the_index(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        store.objects.pop(index_name(261201, "R"))
        results = rematch.rematch(261201, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.REFUSED)
        self.assertEqual(store.objects[index_name(261201, "R")], roads_index.build(roads_elsewhere()))

    def test_export_without_motorways_or_trunk_roads_is_refused(self):
        trunk, motorway = roads()
        link = matcher.Road(8, True, "motorway", True, "", list(ELSEWHERE))
        for exported in ([trunk], [motorway], [trunk, link], []):
            with self.subTest(exported=exported):
                store = storage.MemoryStore()
                results = rematch.rematch(261201, ["R"], corridors(), Calls(result=exported), store)
                self.assertEqual(results[0].action, rematch.FAILED)
                self.assertIn("motorway and trunk", results[0].detail)
                self.assertEqual(store.writes, [])

    def test_changed_configuration_is_uploaded(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(("S1", "S2", "S3")), Calls(), store)
        results = rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(results[0].action, rematch.UPLOADED)
        self.assertEqual(store.writes.count(name(261201, "R")), 2)

    def test_collapse_against_the_same_version_is_refused(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        before = store.objects[name(261201, "R")]
        # A map file whose roads are elsewhere: nothing matches.
        results = rematch.rematch(261201, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.REFUSED)
        self.assertEqual(store.objects[name(261201, "R")], before)

    def test_collapse_against_the_version_before_is_refused(self):
        store = storage.MemoryStore()
        rematch.rematch(261110, ["R"], corridors(), Calls(), store)
        results = rematch.rematch(261201, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.REFUSED)
        self.assertNotIn(name(261201, "R"), store.objects)

    def test_the_newest_version_before_is_the_reference(self):
        store = storage.MemoryStore()
        store.objects[name(261001, "R")] = matcher.to_json({}).encode()
        rematch.rematch(261110, ["R"], corridors(), Calls(), store)
        results = rematch.rematch(261201, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.REFUSED)

    def test_a_later_version_is_not_a_reference(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        results = rematch.rematch(261110, ["R"], corridors(), Calls(result=roads_elsewhere()), store)
        self.assertEqual(results[0].action, rematch.UPLOADED)

    def test_small_loss_is_accepted(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R"], corridors(), Calls(), store, min_share=0.5)
        results = rematch.rematch(261201, ["R"], corridors(("S1", "S2", "S3")), Calls(), store, min_share=0.5)
        self.assertEqual(results[0].action, rematch.UPLOADED)

    def test_unreadable_reference_does_not_block(self):
        store = storage.MemoryStore()
        store.objects[name(261110, "R")] = b"not json"
        results = rematch.rematch(261201, ["R"], corridors(), Calls(), store)
        self.assertEqual(results[0].action, rematch.UPLOADED)

    def test_a_match_file_with_a_near_that_is_not_one_is_replaced(self):
        for near in ('[["S9"],null]', '[[],null]', '"S9"', '[["S9",1e400],null]', '[null,["S9",-5]]'):
            with self.subTest(near=near):
                store = storage.MemoryStore()
                rematch.rematch(261201, ["R", "Q"], corridors(), Calls(), store)
                good = store.objects[name(261201, "R")]
                store.objects[name(261201, "R")] = good.replace(b'"near":[null,', b'"near":%s,"was":[null,'
                                                                % near.encode(), 1)
                self.assertNotEqual(store.objects[name(261201, "R")], good)
                store.writes.clear()
                with self.assertLogs(matcher.log, "WARNING"):
                    results = rematch.rematch(261201, ["R", "Q"], corridors(), Calls(), store)
                self.assertEqual([(r.region, r.action) for r in results],
                                 [("R", rematch.UPLOADED), ("Q", rematch.UNCHANGED)])
                self.assertEqual(store.objects[name(261201, "R")], good)

    def test_a_reference_that_cannot_be_read_in_any_way_does_not_stop_the_run(self):
        for station in ('{"limit_mph":1%s,"runs":[]}' % ("0" * 400), '{"limit_mph":60.0,"runs":[7]}'):
            with self.subTest(station=station):
                store = storage.MemoryStore()
                store.objects[name(261201, "R")] = ('{"stations":{"S2":%s}}' % station).encode()
                results = rematch.rematch(261201, ["R", "Q"], corridors(), Calls(), store)
                self.assertEqual([r.action for r in results], [rematch.UPLOADED, rematch.UPLOADED])

    def test_failure_of_one_region_leaves_the_others(self):
        class Roads:
            def __call__(self, version, region):
                if region == "Bad":
                    raise OSError("no such map")
                return roads()

        store = storage.MemoryStore()
        results = rematch.rematch(261201, ["Bad", "Good"], corridors(), Roads(), store)
        self.assertEqual([r.action for r in results], [rematch.FAILED, rematch.UPLOADED])
        self.assertIn("no such map", results[0].detail)
        self.assertEqual(store.writes,
                         [name(261201, "Good"), index_name(261201, "Good"), geometry_name(261201, "Good")])

    def test_failed_upload_is_a_failure(self):
        class Broken(storage.MemoryStore):
            def write(self, *args):
                raise OSError("denied")

        results = rematch.rematch(261201, ["R"], corridors(), Calls(), Broken())
        self.assertEqual(results[0].action, rematch.FAILED)

    def test_ok_only_if_nothing_failed_or_was_refused(self):
        store = storage.MemoryStore()
        self.assertTrue(rematch.ok(rematch.rematch(261201, ["R"], corridors(), Calls(), store)))
        self.assertTrue(rematch.ok(rematch.rematch(261201, ["R"], corridors(), Calls(), store)))
        elsewhere = Calls(result=roads_elsewhere())
        self.assertFalse(rematch.ok(rematch.rematch(261201, ["R"], corridors(), elsewhere, store)))
        self.assertFalse(rematch.ok(rematch.rematch(261201, ["R"], corridors(), Calls(error=OSError("x")), store)))
        self.assertFalse(rematch.ok([]))


class ManifestTest(unittest.TestCase):
    def test_lists_every_index_of_the_store(self):
        store = storage.MemoryStore()
        rematch.rematch(261201, ["R", "S T"], corridors(), Calls(), store)
        store.objects[index_name(261110, "Old")] = b"{}"
        self.assertEqual(rematch.update_manifest(store), rematch.UPLOADED)
        self.assertEqual(json.loads(store.objects[roads_index.MANIFEST_NAME]),
                         {"version": 1, "regions": [[261110, "Old"], [261201, "R"], [261201, "S T"]]})
        self.assertEqual(store.metadata[roads_index.MANIFEST_NAME], ("application/json", "no-store"))

    def test_written_only_when_it_differs(self):
        store = storage.MemoryStore()
        store.objects[index_name(261201, "R")] = b"{}"
        self.assertEqual(rematch.update_manifest(store), rematch.UPLOADED)
        self.assertEqual(rematch.update_manifest(store), rematch.UNCHANGED)
        self.assertEqual(store.writes, [roads_index.MANIFEST_NAME])
        store.objects[index_name(261201, "S")] = b"{}"
        self.assertEqual(rematch.update_manifest(store), rematch.UPLOADED)
        regions = json.loads(store.objects[roads_index.MANIFEST_NAME])["regions"]
        self.assertEqual(regions, [[261201, "R"], [261201, "S"]])

    def test_empty_store(self):
        store = storage.MemoryStore()
        self.assertEqual(rematch.update_manifest(store), rematch.UPLOADED)
        self.assertEqual(store.objects[roads_index.MANIFEST_NAME], b'{"version":1,"regions":[]}')

    def test_in_a_directory(self):
        with tempfile.TemporaryDirectory() as d:
            store = storage.DirStore(d)
            store.write(index_name(261110, "US_Minnesota_Minneapolis"), b"{}", "application/json", "no-store")
            rematch.update_manifest(store)
            with open(os.path.join(d, "roads", "manifest.json"), "rb") as f:
                self.assertEqual(json.loads(f.read())["regions"], [[261110, "US_Minnesota_Minneapolis"]])


class MapVersionTest(unittest.TestCase):
    def test_version_of_the_countries_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "countries.json")
            with open(path, "w") as f:
                json.dump({"v": 261110, "id": "Countries", "g": []}, f)
            self.assertEqual(rematch.map_version(path), 261110)

    def test_not_a_version(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "countries.json")
            for content in ('{"v": "new"}', "{}", "[1]", '{"v": -3}', '{"v": true}'):
                with open(path, "w") as f:
                    f.write(content)
                with self.assertRaises(ValueError, msg=content):
                    rematch.map_version(path)


class RoadsOfTest(unittest.TestCase):
    """The roads of a map file: downloaded and exported once, then read from the work directory."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.work = self._dir.name
        self.downloads, self.exports = [], []

    def download(self, url, path):
        self.downloads.append(url)
        with open(path, "wb") as f:
            f.write(b"mwm")

    def export(self, mwm, out):
        self.exports.append(os.path.basename(mwm))
        self.assertTrue(os.path.exists(mwm))
        with open(out, "w", encoding="utf-8") as f:
            f.write("7\t1\ttrunk\t0\tI 94\t45.0,-93.30;45.0,-93.29\n")

    def roads_of(self, download=None, export=None):
        return rematch.roads_source(self.work, "https://maps.invalid/maps/", download or self.download, export or self.export)

    def test_downloads_and_exports(self):
        result = self.roads_of()(261201, "US_Saint Cloud")
        self.assertEqual([r.fid for r in result], [7])
        self.assertEqual(self.downloads, ["https://maps.invalid/maps/261201/US_Saint%20Cloud.mwm"])
        self.assertEqual(self.exports, ["US_Saint Cloud.mwm"])

    def test_second_time_from_the_work_directory(self):
        self.roads_of()(261201, "R")
        self.roads_of()(261201, "R")
        self.assertEqual(len(self.downloads), 1)
        self.assertEqual(len(self.exports), 1)

    def test_another_version_is_another_map(self):
        self.roads_of()(261110, "R")
        self.roads_of()(261201, "R")
        self.assertEqual(len(self.downloads), 2)

    def test_map_file_is_not_kept(self):
        self.roads_of()(261201, "R")
        left = [f for _, _, files in os.walk(self.work) for f in files]
        self.assertEqual(left, ["R.roads2.tsv"])

    def test_roads_exported_before_motorways_were_told_apart_are_not_read(self):
        os.makedirs(os.path.join(self.work, "261201"))
        old = os.path.join(self.work, "261201", "R.roads.tsv")
        with open(old, "w", encoding="utf-8") as f:
            f.write("8\t1\ttrunk\t0\tI 35\t45.0,-93.30;45.0,-93.29\n")
        self.assertEqual([r.fid for r in self.roads_of()(261201, "R")], [7])
        self.assertEqual(len(self.exports), 1)

    def test_failed_export_leaves_nothing_to_read_next_time(self):
        def export(mwm, out):
            with open(out, "w") as f:
                f.write("7\t1\ttr")
            raise OSError("traffic_tool failed")

        with self.assertRaises(OSError):
            self.roads_of(export=export)(261201, "R")
        self.assertEqual([f for _, _, files in os.walk(self.work) for f in files], [])
        self.assertEqual(len(self.roads_of()(261201, "R")), 1)

    def test_failed_download_leaves_nothing(self):
        def download(url, path):
            with open(path, "wb") as f:
                f.write(b"half")
            raise OSError("connection lost")

        with self.assertRaises(OSError):
            self.roads_of(download=download)(261201, "R")
        self.assertEqual([f for _, _, files in os.walk(self.work) for f in files], [])

    def test_export_without_roads_is_an_error(self):
        def export(mwm, out):
            open(out, "w").close()

        with self.assertRaises(ValueError):
            self.roads_of(export=export)(261201, "R")


class ToolEnvironmentTest(unittest.TestCase):
    def test_tool_does_not_get_the_token_for_the_bucket(self):
        old = dict(os.environ)
        os.environ.update({rematch.TOKEN_VARIABLE: "secret", "TRAFFIC_OTHER": "kept"})
        try:
            env = rematch.tool_environment()
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertNotIn(rematch.TOKEN_VARIABLE, env)
        self.assertEqual((env["TRAFFIC_OTHER"], env.get("PATH")), ("kept", old.get("PATH")))


if __name__ == "__main__":
    unittest.main()
