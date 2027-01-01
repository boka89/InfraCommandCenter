# SPDX-License-Identifier: Apache-2.0
"""Blueprints: the standards and templates new sites, servers and apps are built from.

Plain text files in one folder of the config repository (default <config path>/blueprints, ICC_BLUEPRINTS_DIR).
ICC shows and edits them; it never applies them to anything. YAML and Markdown can be edited, other files
(scripts) are only listed: they may run on an operator's machine."""
import hashlib
import os
import re

import yaml

MAX = 256_000
EDITABLE = (".yaml", ".yml", ".md")
TEMPLATE = re.compile(r"\{\{|\[\[\s*\w+\s*\]\]")  # Helm/Jinja {{ }} or [[name]]: not valid YAML until it is filled in


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def editable(rel):
    return rel.lower().endswith(EDITABLE)


def describe(text):
    """first sentence of the leading # comment (YAML, scripts) or the first heading (Markdown)"""
    for line in text.splitlines()[:12]:
        t = line.strip()
        if t.startswith("#!") or not t.strip("#=- "):
            continue
        if not t.startswith("#"):
            return ""
        return re.split(r"(?<=[.:;])\s", t.lstrip("# ").strip())[0].rstrip(".:;")[:160]
    return ""


def group(rel):
    """README.md, x.yaml -> Standards; sites/x.yaml -> Sites; templates/app/... -> Template: app"""
    parts = rel.split("/")
    if len(parts) == 1:
        return "Standards"
    if parts[0] == "templates" and len(parts) > 2:
        return f"Template: {parts[1]}"
    return parts[0].replace("-", " ").replace("_", " ").capitalize()


def check(rel, text):
    """ValueError when the text can't be saved as this file; True when the YAML syntax was checked"""
    if len(text.encode()) > MAX:
        raise ValueError("The file is too large (256 KB max).")
    if "\0" in text:
        raise ValueError("The file must be plain text.")
    if rel.lower().endswith(".md") or TEMPLATE.search(text):
        return False
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as ex:
        m = getattr(ex, "problem_mark", None)
        raise ValueError(f"Not valid YAML{f', line {m.line + 1}' if m else ''}: {getattr(ex, 'problem', None) or 'syntax error'}") from None
    return True


class Blueprints:
    def __init__(self, repo_dir, rel):
        self.repo, self.rel = os.path.realpath(repo_dir), rel.strip("/")
        self.root = os.path.join(self.repo, self.rel)

    def enabled(self):
        return bool(self.rel) and os.path.isdir(self.root) and os.path.realpath(self.root) == self.root

    def path(self, rel):
        """absolute path of an existing blueprint file, or None (outside the folder, hidden, a link, missing)"""
        rel = str(rel or "")
        parts = rel.split("/")
        if not self.enabled() or not rel or any(not x or x.startswith(".") for x in parts) or "\\" in rel or "\0" in rel:
            return None
        p = os.path.join(self.root, *parts)
        return p if os.path.realpath(p) == p and os.path.isfile(p) else None

    def read(self, rel):
        """text of a file, or None when it is missing, too large or not text"""
        p = self.path(rel)
        if not p or os.path.getsize(p) > MAX:
            return None
        try:
            with open(p, encoding="utf-8", newline="") as f:
                t = f.read()
        except UnicodeDecodeError:
            return None
        return None if "\0" in t else t

    def files(self):
        out = []
        for d, dirs, names in os.walk(self.root):
            dirs[:] = sorted(x for x in dirs if not x.startswith((".", "__")))
            for n in sorted(names, key=lambda x: (x.lower() != "readme.md", x)):
                rel = os.path.relpath(os.path.join(d, n), self.root).replace(os.sep, "/")
                t = self.read(rel)
                if t is not None:
                    out.append({"path": rel, "group": group(rel), "desc": describe(t), "editable": editable(rel)})
        return out

    def view(self, rel):
        t = self.read(rel)
        if t is None:
            return None
        out = {"path": rel, "text": t, "sha": sha(t), "editable": editable(rel), "desc": describe(t), "template": False, "data": None, "error": ""}
        if rel.lower().endswith((".yaml", ".yml")):
            out["template"] = bool(TEMPLATE.search(t))
            if not out["template"]:
                try:
                    out["data"] = yaml.safe_load(t)
                except yaml.YAMLError:
                    out["error"] = "This file is not valid YAML."
        return out
