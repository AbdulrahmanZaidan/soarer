"""Builds the VS Code extension package (.vsix) from editors/vscode without any npm tools.

A .vsix is a zip archive holding `extension.vsixmanifest`, `[Content_Types].xml` and the
extension files under `extension/`. The extension has no dependencies, so packaging is
copying its files and writing the two manifests from package.json.

    python3 tools/package_vscode.py [--out DIR] [--check]
--check also verifies the archive: manifests parse, every file the package.json refers to
is present, and the JSON files load. Install the result with
    code --install-extension soarer-lang-<version>.vsix
"""
import argparse
import json
import os
import sys
import zipfile
from xml.etree import ElementTree
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "editors", "vscode")
FILES = ["package.json", "extension.js", "language-configuration.json", "README.md",
         "syntaxes/soarer.tmLanguage.json", "snippets/soarer.json", "icon.png"]

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json"/>
  <Default Extension=".js" ContentType="application/javascript"/>
  <Default Extension=".md" ContentType="text/markdown"/>
  <Default Extension=".txt" ContentType="text/plain"/>
  <Default Extension=".png" ContentType="image/png"/>
  <Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""


def manifest(pkg):
    cats = ",".join(pkg.get("categories", []))
    tags = ",".join(["soarer", "gamedev"] + [l["id"] for l in pkg["contributes"].get("languages", [])])
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{escape(pkg['name'])}" Version="{escape(pkg['version'])}" Publisher="{escape(pkg['publisher'])}"/>
    <DisplayName>{escape(pkg['displayName'])}</DisplayName>
    <Description xml:space="preserve">{escape(pkg['description'])}</Description>
    <Tags>{escape(tags)}</Tags>
    <Categories>{escape(cats)}</Categories>
    <GalleryFlags>Public</GalleryFlags>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{escape(pkg['engines']['vscode'])}"/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionDependencies" Value=""/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionPack" Value=""/>
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace"/>
      <Property Id="Microsoft.VisualStudio.Code.LocalizedLanguages" Value=""/>
      <Property Id="Microsoft.VisualStudio.Services.GitHubFlavoredMarkdown" Value="true"/>
      <Property Id="Microsoft.VisualStudio.Services.Content.Pricing" Value="Free"/>
    </Properties>
    <License>extension/LICENSE.txt</License>
    <Icon>extension/icon.png</Icon>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/icon.png" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def referenced_paths(pkg):
    c = pkg["contributes"]
    out = [pkg["main"]]
    out += [l["configuration"] for l in c.get("languages", []) if "configuration" in l]
    out += [g["path"] for g in c.get("grammars", [])]
    out += [s["path"] for s in c.get("snippets", [])]
    if "icon" in pkg:
        out.append(pkg["icon"])
    for l in c.get("languages", []):
        out += list(l.get("icon", {}).values())
    # package paths always use "/", on Windows too
    return [os.path.normpath(p).replace(os.sep, "/") for p in out]


def check(path, pkg):
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for need in ("extension.vsixmanifest", "[Content_Types].xml", "extension/package.json",
                     "extension/LICENSE.txt", "extension/README.md"):
            assert need in names, f"missing {need}"
        ElementTree.fromstring(z.read("extension.vsixmanifest"))
        ElementTree.fromstring(z.read("[Content_Types].xml"))
        for p in referenced_paths(pkg):
            assert "extension/" + p in names, f"package.json refers to {p}, which is not in the package"
        for n in names:
            if n.endswith(".json"):
                json.loads(z.read(n))
        assert not any("node_modules" in n or n.startswith("extension/test") for n in names)
        return sorted(names)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "build"))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    pkg = json.load(open(os.path.join(EXT, "package.json")))
    for p in referenced_paths(pkg):
        if p not in [os.path.normpath(f).replace(os.sep, "/") for f in FILES]:
            sys.exit(f"package.json refers to {p}; add it to FILES in {__file__}")
    os.makedirs(a.out, exist_ok=True)
    out = os.path.join(a.out, f"{pkg['name']}-{pkg['version']}.vsix")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("extension.vsixmanifest", manifest(pkg))
        for f in FILES:
            z.write(os.path.join(EXT, f), "extension/" + f)
        z.write(os.path.join(ROOT, "LICENSE"), "extension/LICENSE.txt")
    size = os.path.getsize(out)
    print(f"wrote {out} ({size / 1024:.1f} KB)")
    if a.check:
        names = check(out, pkg)
        print(f"package checked: {len(names)} files, manifests parse, every referenced file present")


if __name__ == "__main__":
    main()
