"""Synthetic public pins and capability attestations only."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/dispatch"))
import review_profile as profile


class Profile(unittest.TestCase):
    def setUp(self):
        self.case = dict(repository="example/public", pr=23, base="a"*40, head="b"*40,
                         public_verified=True, small=True, safe_to_export=True,
                         local=dict.fromkeys(profile.CHECKS, False),
                         cloud=dict.fromkeys(profile.CHECKS, True))

    def test_cloud_contract(self):
        result = profile.advise(self.case)
        self.assertEqual(result["placement"], "cloud")
        self.assertFalse(result["launch_authorized"])
        self.assertEqual(result["pins"]["base"], "a"*40)
        fields = result["verdict_schema"]["properties"]
        self.assertEqual(fields["head_sha"], {"const": "b"*40})
        self.assertEqual(fields["intent"], {"const": "single"})
        self.assertIn("evidence", fields["findings"]["items"]["required"])
        self.assertIn("Never run tests", result["brief"])
        self.assertNotIn("target", result)

    def test_prefer_verified_local(self):
        self.case["local"] = self.case["cloud"].copy()
        result = profile.advise(self.case)
        self.assertEqual(result["placement"], "local")
        self.assertIn("brief", result)
        self.case["safe_to_export"] = False
        self.assertEqual(profile.advise(self.case), dict(placement="local", launch_authorized=False))
        for key in profile.CHECKS:
            with patch.dict(self.case["local"], {key: False}):
                self.assertEqual(profile.advise(self.case), profile.BLOCKED)

    def test_missing_or_unverified(self):
        for key in profile.CHECKS:
            for value in (False, None, 1):
                with patch.dict(self.case["cloud"], {key: value}):
                    self.assertEqual(profile.advise(self.case), profile.BLOCKED)
        for key in self.case:
            self.assertEqual(profile.advise({k:v for k,v in self.case.items() if k != key}),
                             profile.BLOCKED)

    def test_reject_unsafe_metadata(self):
        for changes in [dict(repository=s) for s in ("org/..", "org/name\n", "a/"+"b"*101,
                        "user@host/repo", "org/repo;id", "org/repo/path")] + [
                dict(head="deadbee"), dict(base="b"*40), dict(head="0"*40), dict(pr=True),
                dict(pr=-1), dict(extra="text"), dict(small=False), dict(public_verified=1),
                dict(public_verified=False), dict(safe_to_export=False)]:
            self.assertEqual(profile.advise(dict(self.case, **changes)), profile.BLOCKED)

    def test_bounded_input_without_echo(self):
        valid = json.dumps(self.case).encode()
        for raw in (b'{"pr":3,'+valid[1:], valid+b" "*4096, b"private", b"\xff"):
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))), \
                    patch.object(sys, "stdout", io.StringIO()) as output:
                self.assertEqual(profile.main(), 1)
                self.assertEqual(json.loads(output.getvalue()), profile.BLOCKED)
