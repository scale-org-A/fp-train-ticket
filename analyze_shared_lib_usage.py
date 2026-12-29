#!/usr/bin/env python3
"""
Analyze shared library usage across microservice modules.

Inputs:
 - --msa-results : path to MSA-Nose JSON results file (contains sharedLibraries)
 - --root        : repo root directory (default: current working directory)
 - --threshold   : fraction of library classes used to consider "entire" usage (default 0.6)
 - --output      : output JSON path (default: shared-lib-usage-report.json)

Limitations/Notes:
 - Heuristic-based: parses package/class/methods with regex (not full Java AST) so it can miss cases.
 - For a library module present in the repo, it indexes .java package/class/method declarations.
 - Usage detection uses imports and word-based occurrences; method attribution is best-effort.
"""

import argparse
import json
import os
import re
from collections import defaultdict

IMPORT_RE = re.compile(r'^\s*import\s+([\w.]+\*?);\s*$', re.MULTILINE)
PACKAGE_RE = re.compile(r'^\s*package\s+([\w.]+);', re.MULTILINE)
CLASS_DECL_RE = re.compile(r'^\s*(?:public\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+(\w+)', re.MULTILINE)
PUBLIC_METHOD_RE = re.compile(r'^\s*public\s+(?:static\s+)?[^\(\)]+\s+(\w+)\s*\(', re.MULTILINE)

def find_module_dir(root, artifact_id):
    # Exact match for folder name
    for dirpath, dirnames, _ in os.walk(root):
        for d in list(dirnames):
            if d == artifact_id:
                return os.path.join(dirpath, d)
    # fallback: search for folder containing artifact_id substring
    for dirpath, dirnames, _ in os.walk(root):
        for d in list(dirnames):
            if artifact_id in d:
                return os.path.join(dirpath, d)
    return None

def list_java_files(module_dir):
    res = []
    src = os.path.join(module_dir, 'src', 'main', 'java')
    if not os.path.isdir(src):
        return res
    for dirpath, _, filenames in os.walk(src):
        for f in filenames:
            if f.endswith('.java'):
                res.append(os.path.join(dirpath, f))
    return res

def index_library(module_dir):
    """
    Parse java files in library module and return:
      classes: dict FQN -> { 'file': path, 'class': name, 'package': pkg, 'methods': set(...) }
      package_prefixes: set of package prefixes seen in library
    """
    classes = {}
    package_prefixes = set()
    for jf in list_java_files(module_dir):
        try:
            txt = open(jf, 'r', encoding='utf-8').read()
        except Exception:
            continue
        pkg_m = PACKAGE_RE.search(txt)
        pkg = pkg_m.group(1) if pkg_m else ''
        package_prefixes.add(pkg)
        # class declarations: could be multiple per file
        for cm in CLASS_DECL_RE.finditer(txt):
            cls_name = cm.group(1)
            fqn = (pkg + '.' + cls_name) if pkg else cls_name
            # collect public methods within this file/class region (best-effort)
            methods = set(m.group(1) for m in PUBLIC_METHOD_RE.finditer(txt))
            classes[fqn] = {'file': jf, 'class': cls_name, 'package': pkg, 'methods': list(methods)}
    return classes, package_prefixes

def scan_microservice_usage(ms_dir, lib_index, lib_package_prefixes):
    """
    Scan microservice sources for usage of classes/methods from lib_index.
    Returns dict:
      {
        'imports': set(imported_fqns_or_wildcards),
        'used_classes': { class_fqn: { 'files': [..], 'methods': [..] } },
        'total_java_files': n
      }
    """
    usage = {'imports': set(), 'used_classes': defaultdict(lambda: {'files': set(), 'methods': set()}), 'total_java_files': 0}
    java_files = list_java_files(ms_dir)
    usage['total_java_files'] = len(java_files)
    # flatten class short names for quick lookup: shortName -> [fqn,...]
    shortname_map = defaultdict(list)
    for fqn, info in lib_index.items():
        shortname_map[info['class']].append(fqn)

    for jf in java_files:
        try:
            txt = open(jf, 'r', encoding='utf-8').read()
        except Exception:
            continue
        # imports
        for imp_m in IMPORT_RE.finditer(txt):
            imp = imp_m.group(1)
            usage['imports'].add(imp)
        # if any import directly matches a class fqn or package prefix, record usage
        for imp in usage['imports']:
            # exact class import
            if imp in lib_index:
                usage['used_classes'][imp]['files'].add(jf)
            # wildcard import or package import (prefix.* or prefix)
            for pkg in lib_package_prefixes:
                if imp.startswith(pkg):
                    # mark potential usage of that package
                    # we will search for short class names below
                    pass
        # scan occurrences of class names (word boundary) and methods
        for short, fqns in shortname_map.items():
            if re.search(r'\b' + re.escape(short) + r'\b', txt):
                # mark all candidate fqns; refine later if possible
                for fqn in fqns:
                    usage['used_classes'][fqn]['files'].add(jf)
                    # check for method usages: look for methodName(
                    for method in lib_index[fqn]['methods']:
                        if re.search(r'\b' + re.escape(method) + r'\s*\(', txt):
                            usage['used_classes'][fqn]['methods'].add(method)
        # additionally, scan for fully qualified references (e.g., com.foo.Bar)
        for fqn in lib_index.keys():
            if re.search(r'\b' + re.escape(fqn) + r'\b', txt):
                usage['used_classes'][fqn]['files'].add(jf)
                for method in lib_index[fqn]['methods']:
                    if re.search(r'\b' + re.escape(method) + r'\s*\(', txt):
                        usage['used_classes'][fqn]['methods'].add(method)

    # normalize sets to lists
    for fqn in list(usage['used_classes'].keys()):
        usage['used_classes'][fqn]['files'] = sorted(list(usage['used_classes'][fqn]['files']))
        usage['used_classes'][fqn]['methods'] = sorted(list(usage['used_classes'][fqn]['methods']))
        if not usage['used_classes'][fqn]['files'] and not usage['used_classes'][fqn]['methods']:
            # remove empty candidates
            del usage['used_classes'][fqn]
    return usage

def analyze(msa_results_path, root, threshold):
    with open(msa_results_path, 'r', encoding='utf-8') as fh:
        data = json.load(fh)

    shared = data.get('sharedLibraryContext', {}).get('sharedLibraries', {})
    report = {'libraries': {}}

    for lib_key, lib_info in shared.items():
        lib_group_artifact = lib_key  # e.g., org.services:ts-common
        group, artifact = lib_group_artifact.split(':', 1) if ':' in lib_group_artifact else (None, lib_group_artifact)
        ms_list = lib_info.get('microservices', [])
        report['libraries'][lib_key] = {'microservices': {}, 'count': lib_info.get('count', len(ms_list))}

        # try to locate library module in repo (only for in-house libs)
        lib_module_dir = find_module_dir(root, artifact)
        lib_index = {}
        lib_package_prefixes = set()
        if lib_module_dir:
            lib_index, lib_package_prefixes = index_library(lib_module_dir)
            if not lib_index:
                # fallback: try to parse any java under module to at least collect package prefixes
                for jf in list_java_files(lib_module_dir):
                    try:
                        txt = open(jf, 'r', encoding='utf-8').read()
                    except Exception:
                        continue
                    pm = PACKAGE_RE.search(txt)
                    if pm:
                        lib_package_prefixes.add(pm.group(1))

        for ms in ms_list:
            # ms string like "fdse.microservice:ts-consign-price-service" -> artifact after colon
            ms_artifact = ms.split(':', 1)[1] if ':' in ms else ms
            ms_dir = find_module_dir(root, ms_artifact)
            if not ms_dir:
                # store not found
                report['libraries'][lib_key]['microservices'][ms] = {'found_in_repo': False}
                continue
            # compute usage
            if lib_index:
                usage = scan_microservice_usage(ms_dir, lib_index, lib_package_prefixes)
                used_classes_count = len(usage['used_classes'])
                total_classes = len(lib_index)
                frac = (used_classes_count / total_classes) if total_classes > 0 else 0.0
                uses_entire = frac >= threshold
                report['libraries'][lib_key]['microservices'][ms] = {
                    'found_in_repo': True,
                    'module_path': os.path.relpath(ms_dir, root),
                    'uses_entire_library': uses_entire,
                    'used_classes_count': used_classes_count,
                    'total_classes_in_library': total_classes,
                    'used_classes': usage['used_classes'],
                    'imports': sorted(list(usage['imports']))
                }
            else:
                # no source for library in repo: attempt heuristic scanning for imports in ms code
                # use groupId as package prefix if available, else artifact token
                prefixes = [group] if group else []
                prefixes.append(artifact)
                # scan ms imports
                ms_java_files = list_java_files(ms_dir)
                found_imports = set()
                found_usage = {}
                for jf in ms_java_files:
                    try:
                        txt = open(jf, 'r', encoding='utf-8').read()
                    except Exception:
                        continue
                    for im in IMPORT_RE.finditer(txt):
                        imp = im.group(1)
                        for p in prefixes:
                            if p and (imp.startswith(p) or p in imp):
                                found_imports.add(imp)
                report['libraries'][lib_key]['microservices'][ms] = {
                    'found_in_repo': True,
                    'module_path': os.path.relpath(ms_dir, root),
                    'uses_entire_library': False,
                    'heuristic_imports': sorted(list(found_imports)),
                    'note': 'Library source not present in repo; reporting imports that match group/artifact heuristics.'
                }
    return report

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--msa-results', required=True, help='MSA-Nose JSON results file')
    p.add_argument('--root', default='.', help='Repository root (default: current dir)')
    p.add_argument('--threshold', type=float, default=0.6, help='fraction threshold to mark "entire" usage (default 0.6)')
    p.add_argument('--output', default='shared-lib-usage-report.json', help='output JSON file path')
    args = p.parse_args()

    report = analyze(args.msa_results, args.root, args.threshold)
    with open(args.output, 'w', encoding='utf-8') as out:
        json.dump(report, out, indent=2)
    print('Report written to', args.output)

if __name__ == '__main__':
    main()
    