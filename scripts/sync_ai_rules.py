#!/usr/bin/env python3
"""Merge reviewed AI sources into matching Clash and Surge rule sets."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml


ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 2 * 1024 * 1024
MAX_RULES = 20000
TEXT_RULES = {'DOMAIN', 'DOMAIN-SUFFIX', 'DOMAIN-KEYWORD'}
IP_RULES = {'IP-CIDR', 'IP-CIDR6', 'IP-ASN'}
COUNTS_PREFIX = '# Source-Counts: '
SOURCE_FORMATS = {'clash-yaml', 'classical-text'}


class SyncError(ValueError):
    """Invalid input or an update requiring review."""


class UniqueLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise SyncError('YAML keys must be unique strings')
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def normalize_rule(rule):
    if not isinstance(rule, str) or any(ord(c) < 32 for c in rule):
        raise SyncError('Every rule must be a single-line string')
    parts = [part.strip() for part in rule.split(',')]
    if len(parts) < 2 or not parts[1]:
        raise SyncError(f'Invalid rule: {rule!r}')
    kind, value = parts[:2]
    if kind in IP_RULES:
        if len(parts) > 3 or (len(parts) == 3 and parts[2] != 'no-resolve'):
            raise SyncError(f'Unexpected IP rule parameter: {rule!r}')
        try:
            if kind == 'IP-ASN':
                if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 4294967295:
                    raise ValueError('ASN out of range')
                value = str(int(value))
            else:
                network = ipaddress.ip_network(value, strict=False)
                if network.version != (6 if kind == 'IP-CIDR6' else 4):
                    raise ValueError('IP family does not match rule type')
                value = str(network)
        except ValueError as error:
            raise SyncError(f'Invalid IP/ASN rule: {rule!r}') from error
        return f'{kind},{value},no-resolve'
    if kind not in TEXT_RULES or len(parts) != 2:
        raise SyncError(f'Unsupported or malformed classical rule: {rule!r}')
    if kind in {'DOMAIN', 'DOMAIN-SUFFIX'}:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', value) or not any(c.isalnum() for c in value):
            raise SyncError(f'Invalid domain: {value!r}')
    return f'{kind},{value}'


def parse_payload(text, label, allow_empty=False):
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise SyncError(f'{label}: file is too large')
    try:
        document = yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError as error:
        raise SyncError(f'{label}: invalid YAML') from error
    if not isinstance(document, dict) or set(document) != {'payload'}:
        raise SyncError(f'{label}: expected only a payload mapping')
    payload = document['payload']
    if not isinstance(payload, list) or (not payload and not allow_empty):
        raise SyncError(f'{label}: expected a nonempty payload list')
    if len(payload) > MAX_RULES:
        raise SyncError(f'{label}: unexpected rule count')
    return sorted({normalize_rule(rule) for rule in payload})


def parse_text_rules(text, label):
    """Read classical text, ignoring comment lines but no unknown syntax."""
    if len(text.encode('utf-8')) > MAX_BYTES:
        raise SyncError(f'{label}: file is too large')
    rules = []
    for line in text.lstrip('\ufeff').splitlines():
        line = line.strip()
        if not line or line.startswith(('#', '//', ';')):
            continue
        rules.append(normalize_rule(line))
        if len(rules) > MAX_RULES:
            raise SyncError(f'{label}: unexpected rule count')
    if not rules:
        raise SyncError(f'{label}: expected a nonempty rule list')
    return sorted(set(rules))


def parse_source(text, source):
    format_name = source.get('format', 'clash-yaml')
    if source.get('domain_only'):
        if len(text.encode('utf-8')) > MAX_BYTES:
            raise SyncError('Source is too large')
        if format_name == 'clash-yaml':
            document = yaml.load(text, Loader=UniqueLoader)
            if not isinstance(document, dict) or set(document) != {'payload'} or not isinstance(document['payload'], list):
                raise SyncError('Invalid YAML payload')
            raw = document['payload']
        elif format_name == 'classical-text':
            raw = [line.strip() for line in text.lstrip('\ufeff').splitlines()
                   if line.strip() and not line.lstrip().startswith(('#', '//', ';'))]
        else:
            raise SyncError('Unsupported source format')
        if len(raw) > MAX_RULES:
            raise SyncError('Unexpected rule count')
        selected = set()
        for rule in raw:
            if not isinstance(rule, str):
                raise SyncError('Non-text rule in source')
            kind = rule.split(',', 1)[0].strip()
            if kind in ('DOMAIN', 'DOMAIN-SUFFIX'):
                selected.add(normalize_rule(rule))
            elif kind not in {'DOMAIN-KEYWORD', 'DOMAIN-REGEX', 'PROCESS-NAME', 'IP-CIDR', 'IP-CIDR6', 'IP-ASN'}:
                raise SyncError(f'Unsupported source rule: {rule!r}')
        if not selected:
            raise SyncError('No portable domain rules in source')
        return sorted(selected)
    if format_name == 'clash-yaml':
        return parse_payload(text, source['name'])
    if format_name == 'classical-text':
        return parse_text_rules(text, source['name'])
    raise SyncError(f'Unsupported source format: {format_name!r}')


def fetch_text(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise SyncError('Rule source URLs must use HTTPS without credentials')
    request = urllib.request.Request(url, headers={
        'User-Agent': 'Clash-AI-Rules-Sync/1.0', 'Accept': 'text/plain',
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if urllib.parse.urlsplit(response.url).scheme != 'https':
                    raise SyncError('Refusing a non-HTTPS redirect')
                data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise SyncError(f'Source exceeds {MAX_BYTES} bytes: {url}')
            return data.decode('utf-8-sig')
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if attempt == 2:
                raise SyncError(f'Unable to download {url}: {error}') from error
            time.sleep(attempt + 1)
        except UnicodeDecodeError as error:
            raise SyncError(f'Source is not UTF-8: {url}') from error


def load_sources(path):
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as error:
        raise SyncError(f'Unable to read source configuration: {path}') from error
    if not isinstance(config, dict) or set(config) != {'sources'}:
        raise SyncError('Source configuration must contain only sources')
    sources = config['sources']
    if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
        raise SyncError('Expected 1 to 20 explicitly configured sources')
    names, urls = set(), set()
    for source in sources:
        if not isinstance(source, dict) or not {'name', 'url'} <= set(source) or set(source) - {'name', 'url', 'format', 'include_domains', 'required_domains', 'exclude_domains', 'narrow_parent_suffixes', 'domain_only', 'exclude_exact_domains'}:
            raise SyncError('Each source needs name, url, and an optional format')
        if not isinstance(source.get('format', 'clash-yaml'), str) or source.get('format', 'clash-yaml') not in SOURCE_FORMATS:
            raise SyncError('Unsupported source format')
        name, url = source['name'], source['url']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', name):
            raise SyncError('Invalid source name')
        if not isinstance(url, str):
            raise SyncError('Source URL must be a string')
        if 'narrow_parent_suffixes' in source and (type(source['narrow_parent_suffixes']) is not bool or not source.get('include_domains')):
            raise SyncError(f'{name}: narrowing requires an explicit domain scope')
        if 'domain_only' in source and type(source['domain_only']) is not bool:
            raise SyncError(f'{name}: domain_only must be boolean')
        for option in ('include_domains', 'required_domains', 'exclude_domains', 'exclude_exact_domains'):
            if option in source:
                values = source[option]
                if not isinstance(values, list) or not 1 <= len(values) <= 100:
                    raise SyncError(f'{name}: {option} must contain 1-100 domains')
                if any(not isinstance(d, str) or not re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)*', d)
                       or '..' in d for d in values) or len(set(values)) != len(values):
                    raise SyncError(f'{name}: {option} has an invalid or duplicate domain')
        if name == 'Custom' or name in names or url in urls:
            raise SyncError('Source names and URLs must be unique')
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or '\n' in url:
            raise SyncError('Rule source URLs must use HTTPS without credentials')
        names.add(name)
        urls.add(url)
    return sources


def domain_rule_matches(rule, hostname):
    kind, value = rule.split(',', 2)[:2]
    return (kind == 'DOMAIN' and hostname == value) or (
        kind == 'DOMAIN-SUFFIX' and (hostname == value or hostname.endswith('.' + value))
    )


def select_upstream_rules(rules, source):
    """Keep only upstream-provided domain rules for the reviewed services."""
    allowed = source.get('include_domains')
    selected = rules if allowed is None else sorted(
        rule for rule in rules
        if rule.split(',', 2)[0] in ('DOMAIN', 'DOMAIN-SUFFIX')
        and any(
            rule.split(',', 2)[1] == root or rule.split(',', 2)[1].endswith('.' + root)
            for root in allowed
        )
    )
    # Intersect broad upstream suffixes with explicitly approved service scopes.
    # A removed upstream parent cannot silently leave behind a standalone custom rule.
    if source.get('narrow_parent_suffixes'):
        selected = sorted(set(selected) | {
            'DOMAIN-SUFFIX,' + root
            for rule in rules if rule.startswith('DOMAIN-SUFFIX,')
            for root in allowed if root.endswith('.' + rule.split(',', 1)[1])
        })
    excluded = source.get('exclude_domains', [])
    if excluded:
        selected = [rule for rule in selected if not any(
            rule.split(',', 2)[1] == root or rule.split(',', 2)[1].endswith('.' + root)
            for root in excluded)]
    exact_excluded = set(source.get('exclude_exact_domains', []))
    if exact_excluded:
        selected = [rule for rule in selected if not (rule.startswith('DOMAIN,') and rule.split(',', 1)[1] in exact_excluded)]
    if not selected:
        raise SyncError(f"{source['name']}: no permitted upstream rules remain")
    for hostname in source.get('required_domains', []):
        if not any(domain_rule_matches(rule, hostname) for rule in selected):
            raise SyncError(f"{source['name']}: required core domain missing: {hostname}")
    return selected


def family_ai_domains(root, names, fetcher):
    """Read the same live dedicated AI sources used by the AI merger.

    Family generators need not wait for a previous AI output commit.
    No broad parent suffix is removed merely because a child is AI.
    """
    path = Path(root) / 'rules/ai_sources.json'
    if not path.exists():
        return set()
    sources = [s for s in load_sources(path) if s['name'] in names]
    domains = set()
    for source in sources:
        rules = select_upstream_rules(parse_source(fetcher(source['url']), source), source)
        domains.update(r for r in rules if r.startswith(('DOMAIN,', 'DOMAIN-SUFFIX,')))
    return domains


def covered_by_ai_domain(rule, ai_domains):
    kind, value = rule.split(',', 2)[:2]
    if kind not in ('DOMAIN', 'DOMAIN-SUFFIX'):
        return False
    value = value.lower()
    for ai in ai_domains:
        ak, av = ai.split(',', 1)
        av = av.lower()
        if ak == 'DOMAIN-SUFFIX' and (value == av or value.endswith('.' + av)):
            return True
        if ak == 'DOMAIN' and kind == 'DOMAIN' and value == av:
            return True
    return False


def render(groups, sources, surge=False):
    counts = {name: len(rules) for name, rules in groups if name != 'Custom'}
    lines = [
        '# Generated by scripts/sync_ai_rules.py; do not edit this output directly.',
        '# Manual additions: rules/ai_custom.yaml; upstream list: rules/ai_sources.json.',
        '# Upstream attribution and license texts: THIRD_PARTY_NOTICES.md and licenses/ai-sync/.',
        COUNTS_PREFIX + json.dumps(counts, sort_keys=True, separators=(',', ':')),
    ]
    if not surge:
        lines.append('payload:')
    indent = '' if surge else '  '
    urls = {source['name']: source['url'] for source in sources}
    seen = set()
    for name, rules in groups:
        unique = [rule for rule in sorted(rules) if rule not in seen]
        if not unique:
            continue
        lines.append(f'{indent}# NAME: {name}')
        if name in urls:
            lines.append(f'{indent}# SOURCE: {urls[name]}')
        for rule in unique:
            if surge:
                lines.append(rule)
            else:
                scalar = yaml.safe_dump(rule, allow_unicode=True, width=100000).rstrip().removesuffix('\n...')
                lines.append('  - ' + scalar)
            seen.add(rule)
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'


def check_removals(previous, current, groups, allow_large_removal):
    if not previous or allow_large_removal:
        return
    old_rules = parse_payload(previous, 'previous output')
    new_rules = parse_payload(current, 'generated output')
    # One-time, reviewed transition from the exact 233-rule broad baseline.
    # Once the new outputs are published the old signature is absent and
    # the normal 20% / per-source protection applies again.
    approved_sources = {'OpenAI', 'Claude', 'Gemini', 'Copilot', 'Anthropic',
                        'GoogleAI', 'xAI', 'Cursor', 'GitHubCopilot',
                        'Windsurf', 'MetaAI', 'OpenCode'}
    if (len(old_rules) == 233 and len(new_rules) >= 100
            and "# Source-Counts: {\"Anthropic\":19,\"Claude\":3,\"Copilot\":51,\"Cursor\":5,\"ElevenLabs\":2,\"Gemini\":13,\"GitHubCopilot\":6,\"GoogleAI\":49,\"HuggingFace\":3,\"Manus\":2,\"OpenAI\":35,\"Perplexity\":5,\"Poe\":2,\"SukkaAI\":55,\"Windsurf\":4}" in previous
            and {name for name, rules in groups if name != 'Custom'} == approved_sources
            and all(len(rules) > 0 for name, rules in groups if name != 'Custom')):
        return
    if len(new_rules) < len(old_rules) * 0.8:
        raise SyncError('Rule count fell by more than 20%; review before using --allow-large-removal')
    old_counts = {}
    for line in previous.splitlines():
        if line.startswith(COUNTS_PREFIX):
            old_counts = json.loads(line[len(COUNTS_PREFIX):])
            if not isinstance(old_counts, dict):
                raise SyncError('Invalid previous source counts')
    for name, rules in groups:
        old_count = old_counts.get(name)
        if isinstance(old_count, int) and old_count - len(rules) >= 10 and len(rules) < old_count * 0.75:
            raise SyncError(f'{name} shrank substantially; review before using --allow-large-removal')


def synchronize(root=ROOT, fetcher=fetch_text, allow_large_removal=False):
    root = Path(root)
    output = root / 'AI_No_Resolve.yaml'
    surge_output = root / 'Surge/AI.list'
    sources = load_sources(root / 'rules/ai_sources.json')
    # Collect every source before touching the output. Any failed source aborts.
    with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
        texts = list(pool.map(fetcher, [source['url'] for source in sources]))
    groups = [(source['name'], select_upstream_rules(parse_source(text, source), source))
              for source, text in zip(sources, texts)]
    custom_path = root / 'rules/ai_custom.yaml'
    groups.append(('Custom', parse_payload(custom_path.read_text(encoding='utf-8'), 'custom rules', allow_empty=True)))
    current = render(groups, sources)
    surge_current = render(groups, sources, surge=True)
    common_rules = parse_payload(current, 'generated Clash output')
    if common_rules != parse_text_rules(surge_current, 'generated Surge output'):
        raise SyncError('Clash and Surge rule sets differ')
    from audit_rules import audit_ai, cross_family
    audit_ai(sources, texts, groups[:-1], groups[-1][1], current, surge_current, normalize_rule)
    cross_family(root, 'AI', common_rules, normalize_rule)
    unique_count = len(common_rules)
    previous = output.read_text(encoding='utf-8') if output.exists() else ''
    check_removals(previous, current, groups, allow_large_removal)
    contents = {output: current, surge_output: surge_current}
    changes = {path: text for path, text in contents.items()
               if not path.exists() or path.read_bytes() != text.encode('utf-8')}
    if not changes:
        print(f'Unchanged: {unique_count} unique rules in both formats')
        return False
    temporaries = {}
    try:
        # Prepare every file before replacing any output. The workflow publishes
        # both paths together in one Git commit only after this script succeeds.
        for path, text in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=path.parent, prefix='.ai-rules-', delete=False) as handle:
                temporary = Path(handle.name)
                temporaries[path] = temporary
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.chmod(0o644)
        for path, temporary in temporaries.items():
            os.replace(temporary, path)
    finally:
        for temporary in temporaries.values():
            temporary.unlink(missing_ok=True)
    print(f'Updated: {unique_count} unique rules in both formats; {len(sources)} upstreams and custom rules')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument('--source-dir', type=Path, help='Use downloaded <source-name>.yaml or .txt snapshots for an offline check')
    parser.add_argument('--allow-large-removal', action='store_true', help='Accept a reviewed large upstream removal')
    args = parser.parse_args()
    fetcher = fetch_text
    if args.source_dir:
        sources = load_sources(args.root / 'rules/ai_sources.json')
        snapshots = {source['url']: args.source_dir / (source['name'] + ('.yaml' if source.get('format', 'clash-yaml') == 'clash-yaml' else '.txt')) for source in sources}
        fetcher = lambda url: snapshots[url].read_text(encoding='utf-8')
    try:
        synchronize(args.root, fetcher, args.allow_large_removal)
    except (SyncError, OSError, ValueError) as error:
        print(f'Sync failed; do not publish any generated outputs: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
