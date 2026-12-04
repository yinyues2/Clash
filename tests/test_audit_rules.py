import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from audit_rules import (
    AuditError, ai_expected, audit_ai, audit_finance, audit_output,
    cross_family, family_expected, finance_expected, domain_covers,
)
from sync_ai_rules import normalize_rule


def outputs(rules):
    return ("payload:\n" + "".join("  - " + r + "\n" for r in rules),
            "".join(r + "\n" for r in rules))


class CoverageAuditTests(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))

    def test_dedicated_finance_missing_alias_is_rejected(self):
        services = [{"name": "OKX", "roots": ["okx.com"]}]
        source = {"name": "OKX", "format": "classical-text", "service": "OKX"}
        raw = "DOMAIN-SUFFIX,okx.com\nDOMAIN-SUFFIX,okx.ac\nDOMAIN,api.new-okx.example\n"
        _, expected, rejected = finance_expected(raw, source, normalize_rule, services)
        self.assertEqual(len(expected), 3)
        self.assertFalse(rejected)
        cl, su = outputs(["DOMAIN-SUFFIX,okx.com"])
        with self.assertRaisesRegex(AuditError, "okx.ac"):
            audit_finance(services, [source], [raw], {"OKX": 3}, cl, su, normalize_rule)
        cl, su = outputs(sorted(expected))
        audit_finance(services, [source], [raw], {"OKX": 3}, cl, su, normalize_rule)

    def test_mixed_scope_and_nonportable_rules_explain_exclusion(self):
        source = {"name": "Mixed", "format": "classical-text"}
        raw = "DOMAIN-SUFFIX,okx.com\nDOMAIN,api.okx.com\nDOMAIN-SUFFIX,notokx.com\nPROCESS-NAME,app.exe\n"
        _, expected, rejected = finance_expected(raw, source, normalize_rule,
                                                [{"name": "OKX", "roots": ["okx.com"]}])
        self.assertEqual(expected, {"DOMAIN-SUFFIX,okx.com", "DOMAIN,api.okx.com"})
        self.assertIn("mixed source", rejected["DOMAIN-SUFFIX,notokx.com"])
        self.assertIn("domain-only", rejected["PROCESS-NAME,app.exe"])

    def test_community_finance_scope_explains_unverified_aliases(self):
        source = {"name": "NewMEXC", "format": "classical-text", "service": "MEXC",
                  "reviewed_domains": ["mexc.com", "mexc.fm"]}
        raw = "DOMAIN-SUFFIX,mexc.com\nDOMAIN,api.mexc.fm\nDOMAIN-SUFFIX,unverified.example\n"
        _, expected, rejected = finance_expected(raw, source, normalize_rule,
                                                [{"name": "MEXC", "roots": ["mexc.com"]}])
        self.assertEqual(expected, {"DOMAIN-SUFFIX,mexc.com", "DOMAIN,api.mexc.fm"})
        self.assertEqual(rejected["DOMAIN-SUFFIX,unverified.example"], "new/community source domain needs review")

    def test_ai_missing_new_domain_is_rejected_even_if_formats_agree(self):
        source = {"name": "AIExample", "format": "classical-text", "domain_only": True,
                  "exclude_domains": ["shared.example"]}
        raw = "DOMAIN-SUFFIX,ai.example\nDOMAIN-SUFFIX,new-ai.example\nDOMAIN-SUFFIX,shared.example\n"
        cl, su = outputs(["DOMAIN-SUFFIX,ai.example"])
        with self.assertRaisesRegex(AuditError, "new-ai.example"):
            audit_ai([source], [raw], [("AIExample", ["DOMAIN-SUFFIX,ai.example"])], [], cl, su, normalize_rule)
        _, expected, rejected = ai_expected(raw, source, normalize_rule)
        self.assertIn("explicit shared", rejected["DOMAIN-SUFFIX,shared.example"])
        cl, su = outputs(sorted(expected))
        audit_ai([source], [raw], [("AIExample", sorted(expected))], [], cl, su, normalize_rule)

    def test_narrowing_is_checked_independently(self):
        source = {"name": "Tencent", "format": "classical-text",
                  "include_domains": ["workbuddy.tencent.example"], "narrow_parent_suffixes": True}
        raw = "DOMAIN-SUFFIX,tencent.example\nDOMAIN,unrelated.tencent.example\n"
        _, expected, rejected = ai_expected(raw, source, normalize_rule)
        self.assertEqual(expected, {"DOMAIN-SUFFIX,workbuddy.tencent.example"})
        self.assertIn("narrowed", rejected["DOMAIN-SUFFIX,tencent.example"])
        self.assertIn("outside", rejected["DOMAIN,unrelated.tencent.example"])

    def test_family_excludes_ai_child_not_shared_parent(self):
        source = {"name": "Google", "format": "classical-text"}
        raw = "DOMAIN-SUFFIX,google.example\nDOMAIN-SUFFIX,ai.google.example\nDOMAIN,api.ai.google.example\nDOMAIN,old-ai.example\n"
        _, expected, rejected = family_expected(raw, source, normalize_rule,
            lambda r: r == "DOMAIN,old-ai.example", {"DOMAIN-SUFFIX,ai.google.example"})
        self.assertEqual(expected, {"DOMAIN-SUFFIX,google.example"})
        self.assertIn("covered by selected AI", rejected["DOMAIN,api.ai.google.example"])
        self.assertIn("outside live", rejected["DOMAIN,old-ai.example"])

    def test_duplicate_or_unapproved_output_is_rejected(self):
        r = "DOMAIN-SUFFIX,example.com"
        extra = "DOMAIN-SUFFIX,unapproved.example"
        cl, su = outputs([r, r])
        with self.assertRaisesRegex(AuditError, "duplicate"):
            audit_output("Test", {r}, cl, su, normalize_rule)
        cl, su = outputs([r, extra])
        with self.assertRaisesRegex(AuditError, "unexpected"):
            audit_output("Test", {r}, cl, su, normalize_rule)
        cl, _ = outputs([r])
        _, su = outputs([r, extra])
        with self.assertRaisesRegex(AuditError, "Surge"):
            audit_output("Test", {r}, cl, su, normalize_rule)

    def test_peer_overlap_is_classified(self):
        self.assertTrue(domain_covers("DOMAIN-SUFFIX,example.com", "DOMAIN,api.example.com"))
        self.assertFalse(domain_covers("DOMAIN-SUFFIX,example.com", "DOMAIN,badexample.com"))
        self.assertFalse(domain_covers("DOMAIN,example.com", "DOMAIN-SUFFIX,example.com"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Surge").mkdir()
            (root / "Surge/Google.list").write_text(
                "DOMAIN-SUFFIX,google.com\nDOMAIN-SUFFIX,ai.google.com\n")
            cross_family(root, "AI", ["DOMAIN-SUFFIX,ai.google.com"], normalize_rule)
            self.assertIn("shared_AI_parent", self.log.getvalue())
            self.assertIn("::warning::AI/Google: exact 1", self.log.getvalue())


if __name__ == "__main__":
    unittest.main()
