#!/usr/bin/env python3
"""
Integrate shared-library classes into microservice modules.

Purpose
- Given the JSON report produced by analyze_shared_lib_usage.py (summary of library usage),
  and a repository root, this script will iterate over libraries that have source present
  in the repository (e.g., the in-house ts-common module) and copy the source files of
  the used classes into the microservice modules that use them.

Important notes / safety
- This script performs filesystem modifications by default. Use --dry-run to preview actions.
- By default it preserves the original package statements (copies classes into the same
  package directory structure under the microservice module). You can optionally rewrite
  the package to the microservice package base using --rewrite-to-ms-package (best-effort).
- The script does NOT:
  - Edit pom.xml or build files to remove dependency declarations.
  - Adjust import statements across the microservice sources after a package rewrite.
  - Attempt to resolve transitive dependencies or inner-class/source formatting issues.
- Test and review changes locally and run a full build after integration.

Usage
  integrate_shared_lib_classes.py --report usage-report.json --root /path/to/repo [options]

Options
  --report PATH           JSON usage report path (required)
  --root PATH             repository root (default: .)
  --libs LIST             comma-separated library keys to process (default: all libraries in report)
  --threshold FLOAT       only process microservices where uses_entire_library==True or used_classes_count/total >= threshold
  --rewrite-to-ms-package
                          Rewrite package declarations of copied classes to the ms base package (best-effort).
  --dry-run               Print actions but do not write files.
  --backup                When copying, if destination file exists, create a .bak copy (default: False).
  --verbose               More logging.

Example:
  integrate_shared_lib_classes.py --report shared-lib-usage-report.json --root ../train-ticket \
    --libs org.services:ts-common --rewrite-to-ms-package --dry-run
"""

from __future__ import annotations
import argparse
import json
import os
import shutil
import re
from typing import Dict, Tuple, List

# Heuristics used by original analyzer; repeat here for package / class detection.
PACKAGE_RE = re.compile(r'^\s*package\s+([\w.]+);', re.MULTILINE)
CLASS_DECL_RE = re.compile(r'^\s*(?:public\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+(\w+)', re.MULTILINE)

def find_module_dir(root: str, artifact_id: str) -> str | None:
    # exact name match first
    for dirpath, dirnames, _ in os.walk(root):
        for d in list(dirnames):
            if d == artifact_id:
                return os.path.join(dirpath, d)
    # fallback: substring match
    for dirpath, dirnames, _ in os.walk(root):
        for d in list(dirnames):
            if artifact_id in d:
                return os.path.join(dirpath, d)
    return None

def list_java_files(module_dir: str) -> List[str]:
    res = []
    src = os.path.join(module_dir, 'src', 'main', 'java')
    if not os.path.isdir(src):
        return res
    for dirpath, _, filenames in os.walk(src):
        for f in filenames:
            if f.endswith('.java'):
                res.append(os.path.join(dirpath, f))
    return res

def index_library(module_dir: str) -> Tuple[Dict[str, Dict], set]:
    """
    Return an index mapping FQN -> { 'file': path, 'class': name, 'package': pkg } and set of package prefixes.
    """
    classes = {}
    package_prefixes = set()
    for jf in list_java_files(module_dir):
        try:
            txt = open(jf, 'r', encoding='utf-8').read()
        except Exception:
            continue
        pm = PACKAGE_RE.search(txt)
        pkg = pm.group(1) if pm else ''
        if pkg:
            package_prefixes.add(pkg)
        for cm in CLASS_DECL_RE.finditer(txt):
            cls_name = cm.group(1)
            fqn = (pkg + '.' + cls_name) if pkg else cls_name
            classes[fqn] = {'file': jf, 'class': cls_name, 'package': pkg}
    return classes, package_prefixes

def make_package_path(package: str) -> str:
    return package.replace('.', os.sep) if package else ''

def read_report(path: str) -> Dict:
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)

def detect_ms_base_package(ms_module_dir: str) -> str | None:
    """
    Heuristic: look for any java file with a package declaration and
    choose the most common package prefix (first two segments).
    """
    packages = []
    for jf in list_java_files(ms_module_dir):
        try:
            txt = open(jf, 'r', encoding='utf-8').read()
        except Exception:
            continue
        pm = PACKAGE_RE.search(txt)
        if pm:
            packages.append(pm.group(1))
    if not packages:
        return None
    # return the most common first-two-segments prefix
    counts = {}
    for p in packages:
        parts = p.split('.')
        key = '.'.join(parts[:2]) if len(parts) >= 2 else p
        counts[key] = counts.get(key, 0) + 1
    base = max(counts, key=counts.get)
    return base

def rewrite_package_declaration(src_text: str, new_package: str) -> str:
    """
    Replace or add a package declaration to new_package.
    """
    if not new_package:
        # remove package declaration if any
        return re.sub(r'^\s*package\s+[\w.]+;\s*', '', src_text, flags=re.MULTILINE)
    if PACKAGE_RE.search(src_text):
        return PACKAGE_RE.sub(f'package {new_package};', src_text, count=1)
    # add package at top
    return f'package {new_package};\n\n' + src_text

def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)

def copy_class_file(src_file: str, dst_file: str, dry_run: bool=False, backup: bool=False) -> None:
    if os.path.exists(dst_file):
        if backup:
            bak = dst_file + '.bak'
            if dry_run:
                print(f'[DRY-RUN] Would back up existing {dst_file} -> {bak}')
            else:
                shutil.copy2(dst_file, bak)
                print(f'Backed up {dst_file} -> {bak}')
    if dry_run:
        print(f'[DRY-RUN] Would copy {src_file} -> {dst_file}')
    else:
        ensure_dir(os.path.dirname(dst_file))
        shutil.copy2(src_file, dst_file)
        print(f'Copied {src_file} -> {dst_file}')

def write_class_file_with_package(src_file: str, dst_file: str, new_package: str, dry_run: bool=False, backup: bool=False) -> None:
    try:
        src_text = open(src_file, 'r', encoding='utf-8').read()
    except Exception as e:
        print(f'ERROR reading {src_file}: {e}')
        return
    new_text = rewrite_package_declaration(src_text, new_package) if new_package is not None else src_text
    if os.path.exists(dst_file) and backup and not dry_run:
        shutil.copy2(dst_file, dst_file + '.bak')
    if dry_run:
        print(f'[DRY-RUN] Would write file {dst_file} with package {new_package}')
    else:
        ensure_dir(os.path.dirname(dst_file))
        with open(dst_file, 'w', encoding='utf-8') as fh:
            fh.write(new_text)
        print(f'Wrote {dst_file} (package={new_package})')

def integrate_library_classes(report: Dict, repo_root: str, libs_to_process: List[str]=None,
                              threshold: float=0.0, rewrite_to_ms_package: bool=False,
                              dry_run: bool=False, backup: bool=False, verbose: bool=False) -> None:
    libs = report.get('libraries', {})
    if libs_to_process:
        libs = {k: v for k, v in libs.items() if k in libs_to_process}
        missing = set(libs_to_process) - set(libs.keys())
        if missing:
            print(f'Warning: requested libraries not found in report: {missing}')

    for lib_key, lib_info in libs.items():
        # derive artifact token from lib_key (artifact after ':')
        artifact = lib_key.split(':', 1)[1] if ':' in lib_key else lib_key
        lib_module_dir = find_module_dir(repo_root, artifact)
        if not lib_module_dir:
            if verbose:
                print(f'Library {lib_key}: source module not found in repo, skipping.')
            continue
        if verbose:
            print(f'Processing library {lib_key} (module: {lib_module_dir})')

        lib_index, _ = index_library(lib_module_dir)
        if not lib_index:
            if verbose:
                print(f'No java classes found for library {lib_key} under {lib_module_dir}, skipping.')
            continue

        for ms_key, ms_info in lib_info.get('microservices', {}).items():
            # skip microservices not found in repo
            if not ms_info.get('found_in_repo', False):
                if verbose:
                    print(f'  Microservice {ms_key}: not in repo, skipping.')
                continue
            used_count = ms_info.get('used_classes_count', 0)
            total = ms_info.get('total_classes_in_library', None)
            # apply threshold filter
            if total and threshold > 0.0:
                frac = used_count / total if total else 0.0
                if frac < threshold:
                    if verbose:
                        print(f'  Microservice {ms_key}: usage fraction {frac:.2f} below threshold {threshold}, skipping.')
                    continue

            ms_module_path = ms_info.get('module_path')
            if not ms_module_path:
                if verbose:
                    print(f'  Microservice {ms_key}: module_path missing, skipping.')
                continue
            ms_module_dir = os.path.join(repo_root, ms_module_path)
            if not os.path.isdir(ms_module_dir):
                if verbose:
                    print(f'  Microservice {ms_key}: module dir {ms_module_dir} not found, skipping.')
                continue

            # Determine target base package if rewriting
            ms_base_pkg = None
            if rewrite_to_ms_package:
                ms_base_pkg = detect_ms_base_package(ms_module_dir)
                if verbose:
                    print(f'  Microservice {ms_key}: detected base package {ms_base_pkg}')

            used_classes = ms_info.get('used_classes', {})
            if not used_classes:
                if verbose:
                    print(f'  Microservice {ms_key}: no used classes listed, skipping.')
                continue

            # For each used class FQN, find source file in lib_index and copy.
            for fqn in used_classes.keys():
                if fqn not in lib_index:
                    print(f'    Warning: class {fqn} not found in library index; skipping.')
                    continue
                src_info = lib_index[fqn]
                src_file = src_info['file']
                src_pkg = src_info['package']
                class_name = src_info['class']

                # Determine destination package and path
                if rewrite_to_ms_package and ms_base_pkg:
                    # map original package segments into ms base package; keep last segment(s) to avoid collisions
                    # naive mapping: new_pkg = ms_base_pkg + '.' + last_segment_of_original_package (if exists)
                    orig_parts = src_pkg.split('.') if src_pkg else []
                    suffix = orig_parts[-1] if orig_parts else src_pkg or ''
                    new_pkg = ms_base_pkg + ('.' + suffix if suffix else '')
                else:
                    new_pkg = src_pkg  # preserve original package

                dst_package_path = make_package_path(new_pkg)
                ms_src_root = os.path.join(ms_module_dir, 'src', 'main', 'java')
                dst_dir = os.path.join(ms_src_root, dst_package_path) if dst_package_path else ms_src_root
                dst_file = os.path.join(dst_dir, os.path.basename(src_file))

                # If not rewriting package, we can try copying into the same package path structure under ms module
                if not rewrite_to_ms_package:
                    # keep original package structure (already assigned to dst_dir)
                    pass

                # If we are preserving package but the class's package directory may already exist under library path,
                # still copy it under the microservice module tree so the microservice has a local copy.
                if rewrite_to_ms_package:
                    # write file with rewritten package declaration
                    write_class_file_with_package(src_file, dst_file, new_pkg, dry_run=dry_run, backup=backup)
                else:
                    # copy file as-is
                    copy_class_file(src_file, dst_file, dry_run=dry_run, backup=backup)

            print(f'  Integrated classes for microservice {ms_key} into {ms_module_dir}')

def parse_args():
    p = argparse.ArgumentParser(description='Integrate shared library classes into microservice modules.')
    p.add_argument('--report', required=True, help='Path to shared-lib usage JSON report')
    p.add_argument('--root', default='.', help='Repository root directory (default: current dir)')
    p.add_argument('--libs', default=None, help='Comma-separated library keys to process (e.g., "org.services:ts-common")')
    p.add_argument('--threshold', type=float, default=0.0, help='Minimum fraction of classes used to process ms (default 0)')
    p.add_argument('--rewrite-to-ms-package', action='store_true', help='Rewrite package declarations to microservice base package (best-effort)')
    p.add_argument('--dry-run', action='store_true', help='Do not write files; only print intended actions')
    p.add_argument('--backup', action='store_true', help='Back up existing destination files with .bak')
    p.add_argument('--verbose', action='store_true', help='Verbose logging')
    return p.parse_args()

def main():
    args = parse_args()
    report = read_report(args.report)
    libs_to_process = [s.strip() for s in args.libs.split(',')] if args.libs else None
    integrate_library_classes(report, args.root, libs_to_process,
                              threshold=args.threshold,
                              rewrite_to_ms_package=args.rewrite_to_ms_package,
                              dry_run=args.dry_run,
                              backup=args.backup,
                              verbose=args.verbose)

if __name__ == '__main__':
    main()