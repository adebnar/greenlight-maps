import contextlib
import io
import json
import unittest

from traffic_server import crowd, simulate_reports

R = "US_Minnesota_Minneapolis"
V = 261110
T0 = 1795881600


class ReportBodyTest(unittest.TestCase):
    def test_is_a_report_the_server_parses(self):
        body = simulate_reports.report_body(R, V, 48213, 4, 9, False, 1, T0)
        self.assertEqual(crowd.parse_report(body), crowd.Report(R, V, 48213, 4, 9, False, 1, T0))

    def test_has_the_keys_in_the_order_of_the_phone_and_no_spaces(self):
        body = simulate_reports.report_body(R, V, 5641, 0, 4, True, 0, T0)
        self.assertEqual(body, b'{"r":"US_Minnesota_Minneapolis","v":261110,"f":5641,"a":0,"b":4,"d":1,"g":0,'
                               b'"t":1795881600}')

    def test_time_is_rounded_down_to_five_minutes(self):
        for now, t in ((T0, T0), (T0 + 1, T0), (T0 + 299.9, T0), (T0 + 300, T0 + 300), (T0 - 0.5, T0 - 300)):
            with self.subTest(now=now):
                body = simulate_reports.report_body(R, V, 1, 0, 0, False, 1, now)
                self.assertEqual(json.loads(body)["t"], t)


class SendersTest(unittest.TestCase):
    def test_one_address_per_sender_from_the_first(self):
        self.assertEqual(simulate_reports.senders("10.0.0.", 1, 3), ["10.0.0.1", "10.0.0.2", "10.0.0.3"])
        self.assertEqual(simulate_reports.senders("10.0.0.", 3, 1), ["10.0.0.3"])
        self.assertEqual(simulate_reports.senders("2001:db8::", 9, 2), ["2001:db8::9", "2001:db8::10"])

    def test_no_senders(self):
        self.assertEqual(simulate_reports.senders("10.0.0.", 1, 0), [])


class ArgumentsTest(unittest.TestCase):
    def test_refuses_what_the_server_would_not_parse(self):
        base = ["--url", "http://127.0.0.1:1/", "--region", R, "--map-version", str(V), "--feature", "1"]
        for extra in (["--first", "5", "--last", "4"], ["--group", "6"], ["--direction", "2"], ["--senders", "-1"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                simulate_reports.parse_args(base + extra)

    def test_defaults(self):
        args = simulate_reports.parse_args(["--url", "http://127.0.0.1:1/", "--region", R, "--map-version", str(V),
                                            "--feature", "7"])
        self.assertEqual((args.first, args.last, args.direction, args.group, args.senders, args.first_sender),
                         (0, 0, 0, 1, 3, 1))
        self.assertEqual(args.sender_base, "10.0.0.")

    def test_report_url(self):
        self.assertEqual(simulate_reports.report_url("http://127.0.0.1:8081/"), "http://127.0.0.1:8081/report")
        self.assertEqual(simulate_reports.report_url("http://127.0.0.1:8081"), "http://127.0.0.1:8081/report")


if __name__ == "__main__":
    unittest.main()
