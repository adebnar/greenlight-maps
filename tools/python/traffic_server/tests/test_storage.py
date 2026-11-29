import os
import tempfile
import unittest
from unittest import mock

from traffic_server import storage


class DirStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = storage.DirStore(self.tmp.name)

    def files(self):
        found = []
        for root, _, names in os.walk(self.tmp.name):
            found += [os.path.relpath(os.path.join(root, n), self.tmp.name) for n in names]
        return sorted(found)

    def test_round_trip(self):
        self.assertIsNone(self.store.read("crowd/state.json"))
        self.store.write("crowd/state.json", b"{}", "application/json", "no-store")
        self.assertEqual(self.store.read("crowd/state.json"), b"{}")
        self.store.write("crowd/state.json", b"[1]", "application/json", "no-store")
        self.assertEqual(self.store.read("crowd/state.json"), b"[1]")
        self.assertEqual(self.files(), ["crowd/state.json"])

    def test_list(self):
        for name in ["roads/261110/B.reportable.json", "roads/261110/A.reportable.json", "crowd/state.json"]:
            self.store.write(name, b"x", "application/json", "no-store")
        roads = ["roads/261110/A.reportable.json", "roads/261110/B.reportable.json"]
        self.assertEqual(self.store.list("roads/"), roads)
        self.assertEqual(self.store.list(""), ["crowd/state.json", "roads/261110/A.reportable.json",
                                               "roads/261110/B.reportable.json"])
        self.assertEqual(self.store.list("match/"), [])

    def test_no_partial_file_after_a_failed_write(self):
        self.store.write("crowd/state.json", b"old", "application/json", "no-store")
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.write("crowd/state.json", b"new", "application/json", "no-store")
        self.assertEqual(self.store.read("crowd/state.json"), b"old")
        self.assertEqual(self.files(), ["crowd/state.json"])

    def test_names_stay_inside(self):
        for name in ["../x", "/etc/x", "a/../../x", ""]:
            with self.assertRaises(OSError):
                self.store.write(name, b"x", "text/plain", "no-store")
            with self.assertRaises(OSError):
                self.store.read(name)


if __name__ == "__main__":
    unittest.main()
