"""Independent coverage audit of the exact input snapshot used for generation.

Report policy exclusions separately from missing eligible entries. No live refetch,
no fabricated domains, and no silent missing or extra rule in generated output.
"""
from collections import Counter
from itertools import combinations
import ipaddress
import json
import os
from pathlib import Path

import yaml


DOMAIN_TYPES = {"DOMAIN", "DOMAIN-SUFFIX"}
PORTABLE_TYPES = DOMAIN_TYPES | {"DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "IP-ASN"}
SKIP_TYPES = {"PROCESS-NAME", "DOMAIN-REGEX"}


class AuditError(ValueError):
    """An eligible rule is absent, an unapproved rule was added, or outputs differ."""


def raw_entries(text, source):
    if source.get("format", "clash-yaml") == "clash-yaml":
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict) or set(doc) != {"payload"} or not isinstance(doc["payload"], list):
            raise AuditError("Audit: invalid YAML")
        entries = doc["payload"]
    else:
        entries = [line.strip() for line in text.lstrip("\ufeff").splitlines()
                   if line.strip() and not line.lstrip().startswith(("#", ";", "//"))]
    if any(not isinstance(rule, str) for rule in entries):
        raise AuditError("Audit: non-text input rule")
    return entries


def parts(rule):
    return rule.split(",", 2)[:2]


def in_scope(value, roots):
    # Label-boundary comparison, never substring matching.
    labels = value.split(".")
    return any(".".join(labels[i:]) in roots for i in range(len(labels)))


def domain_covers(cover, target):
    ck, cv = parts(cover)
    tk, tv = parts(target)
    if tk not in DOMAIN_TYPES:
        return False
    if ck == "DOMAIN":
        return tk == "DOMAIN" and cv.lower() == tv.lower()
    if ck == "DOMAIN-SUFFIX":
        return in_scope(tv.lower(), {cv.lower()})
    if ck == "DOMAIN-KEYWORD":
        return cv.lower() in tv.lower()
    return False


def normalize_entries(entries, normalize, domain_only=False, portable_only=False, lowercase=False):
    rules, rejected = set(), {}
    for raw in entries:
        kind = raw.split(",", 1)[0].strip()
        if domain_only and kind in (PORTABLE_TYPES | SKIP_TYPES) - DOMAIN_TYPES:
            rejected[raw] = "domain-only policy (shared network or non-portable type)"
            continue
        if portable_only and kind in SKIP_TYPES:
            rejected[raw] = "client-specific process/regex"
            continue
        if kind not in PORTABLE_TYPES:
            raise AuditError(f"Audit: unknown rule type {kind!r}")
        rule = normalize(raw)
        if lowercase:
            k, v = parts(rule)
            rule = k + "," + v.lower()
        rules.add(rule)
    return rules, rejected


def ai_expected(text, source, normalize):
    raw = raw_entries(text, source)
    rules, rejected = normalize_entries(raw, normalize, domain_only=source.get("domain_only", False))
    expected = set()
    scope = set(source.get("include_domains", []))
    excluded = set(source.get("exclude_domains", []))
    exact = set(source.get("exclude_exact_domains", []))
    for rule in rules:
        kind, value = parts(rule)
        candidates = set()
        if not scope or (kind in DOMAIN_TYPES and in_scope(value, scope)):
            candidates.add(rule)
        if scope and source.get("narrow_parent_suffixes") and kind == "DOMAIN-SUFFIX":
            candidates.update("DOMAIN-SUFFIX," + root for root in scope if root != value and in_scope(root, {value}))
        if not candidates:
            rejected[rule] = "outside selected service scope (mixed source)"
            continue
        for candidate in candidates:
            ck, cv = parts(candidate)
            if in_scope(cv, excluded) or (ck == "DOMAIN" and cv in exact):
                rejected[candidate] = "explicit shared/non-AI exclusion"
            else:
                expected.add(candidate)
        if rule not in candidates:
            rejected[rule] = "broad parent narrowed to selected service"
    return raw, expected, rejected


def family_expected(text, source, normalize, static_excluded, live_ai):
    raw = raw_entries(text, source)
    rules, rejected = normalize_entries(raw, normalize, portable_only=True)
    expected = set()
    for rule in rules:
        if any(domain_covers(ai, rule) for ai in live_ai):
            rejected[rule] = "covered by selected AI upstream"
        elif static_excluded(rule):
            rejected[rule] = "explicit AI exclusion outside live selected AI scope"
        else:
            expected.add(rule)
    return raw, expected, rejected


def finance_expected(text, source, normalize, services):
    raw = raw_entries(text, source)
    rules, rejected = normalize_entries(raw, normalize, domain_only=True, lowercase=True)
    dedicated = source.get("service")
    scope = set(source.get("reviewed_domains", []))
    roots = {root for service in services for root in service["roots"]}
    expected = set()
    for rule in rules:
        if dedicated and scope and not in_scope(parts(rule)[1], scope):
            rejected[rule] = "new/community source domain needs review"
        elif dedicated or in_scope(parts(rule)[1], roots):
            expected.add(rule)
        else:
            rejected[rule] = "outside selected financial service scope (mixed source)"
    return raw, expected, rejected


def difference(label, expected, actual):
    missing = set(expected) - set(actual)
    extra = set(actual) - set(expected)
    if missing or extra:
        raise AuditError(f"{label}: missing={json.dumps(sorted(missing))}; unexpected={json.dumps(sorted(extra))}")


def summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n" + "\n".join(lines) + "\n")


def audit_source(name, raw, expected, rejected, actual=None):
    if actual is not None:
        difference("Coverage " + name, expected, actual)
    reasons = Counter(rejected.values())
    print(f"Coverage audit {name}: {len(raw)} input rows; {len(expected)} eligible unique rules; {len(rejected)} policy exclusions")
    for rule, reason in sorted(rejected.items()):
        print("AUDIT EXCLUDED " + json.dumps({"source": name, "rule": rule, "reason": reason}, ensure_ascii=True))
    if reasons.get("explicit AI exclusion outside live selected AI scope"):
        print(f"::warning::{name} contains explicitly excluded AI rules not covered by the selected live AI sources; see audit log")
    return (name, len(raw), len(expected), len(rejected), ", ".join(f"{k}: {v}" for k, v in sorted(reasons.items())) or "none")


def audit_output(family, expected, clash, surge, normalize):
    yaml_rules = [normalize(r) for r in raw_entries(clash, {"format": "clash-yaml"})]
    text_rules = [normalize(r) for r in raw_entries(surge, {"format": "classical-text"})]
    for label, rows in (("Clash", yaml_rules), ("Surge", text_rules)):
        if len(rows) != len(set(rows)):
            raise AuditError(f"{family} {label}: duplicate generated entries")
        difference(f"{family} {label} eligible-rule coverage", expected, rows)
    print(f"{family}: all {len(expected)} eligible unique rules are present in both output formats")


def coverage_summary(family, records, expected):
    lines = [f"### {family} upstream coverage",
             f"**{len(expected)} / {len(expected)} expected unique output rules verified in both formats.**",
             "", "| Source | Input rows | Eligible unique | Excluded | Exclusion reasons |",
             "| --- | ---: | ---: | ---: | --- |"]
    lines += [f"| {name} | {total} | {eligible} | {removed} | {reason} |"
              for name, total, eligible, removed, reason in records]
    lines += ["", "Input rows may contain duplicates; excluded rules and their reasons are listed in the job log.",
              "Coverage measures the configured sources and policy, not every real-world app request."]
    summary(lines)


def audit_ai(sources, texts, groups, custom, clash, surge, normalize):
    if len(sources) != len(texts) or len(sources) != len(groups):
        raise AuditError('AI input/source/group count mismatch')
    records, expected = [], set(custom)
    for source, text, (name, actual) in zip(sources, texts, groups):
        if name != source["name"]:
            raise AuditError("AI source/group order mismatch")
        raw, rules, rejected = ai_expected(text, source, normalize)
        records.append(audit_source(name, raw, rules, rejected, actual))
        expected.update(rules)
    audit_output("AI", expected, clash, surge, normalize)
    coverage_summary("AI", records, expected)


def audit_family(family, sources, texts, groups, static_excluded, live_ai, clash, surge, normalize):
    if len(sources) != len(texts) or len(sources) != len(groups):
        raise AuditError(f'{family} input/source/group count mismatch')
    records, expected = [], set()
    for source, text, (name, actual) in zip(sources, texts, groups):
        if name != source["name"]:
            raise AuditError(f"{family} source/group order mismatch")
        raw, rules, rejected = family_expected(text, source, normalize, static_excluded, live_ai)
        records.append(audit_source(name, raw, rules, rejected, actual))
        expected.update(rules)
    audit_output(family, expected, clash, surge, normalize)
    coverage_summary(family, records, expected)


def audit_finance(services, sources, texts, counts, clash, surge, normalize):
    if len(sources) != len(texts) or set(counts) != {s['name'] for s in sources}:
        raise AuditError('Finance input/source/count mismatch')
    records = []
    expected = {"DOMAIN-SUFFIX," + s["roots"][0] for s in services}
    for source, text in zip(sources, texts):
        raw, rules, rejected = finance_expected(text, source, normalize, services)
        if counts.get(source["name"]) != len(rules):
            raise AuditError(f"Finance {source['name']}: eligible source count differs")
        records.append(audit_source(source["name"], raw, rules, rejected))
        pending = [rule for rule, reason in rejected.items() if reason == "new/community source domain needs review"]
        if pending:
            msg = f"{source['name']}: {len(pending)} community-source domains outside reviewed scope; inspect AUDIT EXCLUDED entries"
            print("::warning::" + msg)
            summary([msg])
        expected.update(rules)
    audit_output("Finance", expected, clash, surge, normalize)
    coverage_summary("Finance", records, expected)
    dedicated = {s.get("service") for s in sources}
    missing = [s["name"] for s in services if s["name"] not in dedicated]
    if missing:
        msg = "Finance services without a dedicated source (mixed source/primary domain only): " + ", ".join(missing)
        print("::warning::" + msg)
        summary([msg])


FAMILY_ORDER = ("AI", "Google", "Meta", "Finance")


def cross_family(root, family, candidate, normalize):
    """Advisory peer audit: peer outputs can lag behind independently running jobs."""
    lists = {family: set(candidate)}
    for name in FAMILY_ORDER:
        if name == family:
            continue
        path = Path(root) / "Surge" / (name + ".list")
        if path.exists():
            lists[name] = {normalize(r) for r in raw_entries(path.read_text(encoding="utf-8"), {"format": "classical-text"})}
    messages = [f"### {family} cross-family overlap audit",
                "Reference order: AI → Google → Meta → Finance. Shared parent/keyword/IP matches may be legitimate; client priority matters."]
    for first, second in combinations(FAMILY_ORDER, 2):
        if family not in (first, second) or first not in lists or second not in lists:
            continue
        a, b = lists[first], lists[second]
        exact = a & b
        da = [r for r in a if parts(r)[0] in DOMAIN_TYPES]
        db = [r for r in b if parts(r)[0] in DOMAIN_TYPES]
        ka = [r for r in a if parts(r)[0] == "DOMAIN-KEYWORD"]
        kb = [r for r in b if parts(r)[0] == "DOMAIN-KEYWORD"]
        shadows = {(x, y) for x in da + ka for y in db if x != y and domain_covers(x, y)}
        parents = {(x, y) for x in da for y in db + kb if x != y and domain_covers(y, x)}
        expected_parent = parents if first == "AI" and second in ("Google", "Meta") else set()
        unexpected = parents - expected_parent
        na = [(r, ipaddress.ip_network(parts(r)[1])) for r in a if parts(r)[0] in ("IP-CIDR", "IP-CIDR6")]
        nb = [(r, ipaddress.ip_network(parts(r)[1])) for r in b if parts(r)[0] in ("IP-CIDR", "IP-CIDR6")]
        ips = {(x, y) for x, nx in na for y, ny in nb if nx.version == ny.version and nx.overlaps(ny) and x != y}
        for label, values in (("exact", exact), ("earlier_shadows_later", shadows),
                              ("shared_AI_parent", expected_parent), ("other_parent_overlap", unexpected),
                              ("network_overlap", ips)):
            for value in sorted(values):
                print("AUDIT OVERLAP " + json.dumps({"pair": [first, second], "kind": label, "rules": value}))
        msg = (f"{first}/{second}: exact {len(exact)}, earlier shadows {len(shadows)}, "
               f"expected shared AI parents/keywords {len(expected_parent)}, other domain overlaps {len(unexpected)}, "
               f"overlapping IP ranges {len(ips)}")
        print(msg)
        if exact or shadows or unexpected or ips:
            print("::warning::" + msg + "; review peer versions and client order")
        messages.append("- " + msg)
    messages.append("Overlap warnings are advisory because sibling jobs can be publishing concurrently; coverage errors block publication.")
    summary(messages)
