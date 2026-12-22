#!/usr/bin/env python3
"""Build local_assets/resume-then-review-<version>.vsix from the working tree. Standard library only; the result is reproducible."""
import json, pathlib, re, sys, zipfile
from xml.sax.saxutils import escape, quoteattr
from install import FILES

P = pathlib.Path
HERE = P(__file__).resolve().parent
TYPES = {".css": "text/css", ".html": "text/html", ".js": "application/javascript", ".json": "application/json", ".md": "text/markdown",
         ".py": "text/x-python", ".svg": "image/svg+xml", ".vsixmanifest": "text/xml"}
SKIP = {"test", "node_modules", "cli", ".vscodeignore", ".DS_Store"}


def contents():
    base = HERE / "vscode"
    for f in sorted(base.rglob("*")):
        parts = f.relative_to(base).parts
        if f.is_file() and not SKIP & set(parts): yield "extension/" + "/".join(parts).replace("README.md", "readme.md"), f.read_bytes()
    for name in (*FILES, "install.py"): yield "extension/cli/" + name, (HERE / name).read_bytes()


def manifest(p):
    prop = lambda key, value: f"      <Property Id={quoteattr(key)} Value={quoteattr(value)} />"
    code = "Microsoft.VisualStudio.Code."
    props = [prop(code + "Engine", p["engines"]["vscode"]), prop(code + "ExtensionDependencies", ""), prop(code + "ExtensionPack", ""),
             prop(code + "ExtensionKind", ",".join(p["extensionKind"])), prop(code + "LocalizedLanguages", ""), prop(code + "ExecutesCode", "true"),
             prop("Microsoft.VisualStudio.Services.GitHubFlavoredMarkdown", "true"), prop("Microsoft.VisualStudio.Services.Content.Pricing", "Free")]
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id={quoteattr(p["name"])} Version={quoteattr(p["version"])} Publisher={quoteattr(p["publisher"])} />
    <DisplayName>{escape(p["displayName"])}</DisplayName>
    <Description xml:space="preserve">{escape(p["description"])}</Description>
    <Categories>{escape(",".join(p["categories"]))}</Categories>
    <GalleryFlags>Public</GalleryFlags>
    <Properties>
{chr(10).join(props)}
    </Properties>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/readme.md" Addressable="true" />
  </Assets>
</PackageManifest>
"""


def main():
    package = json.loads((HERE / "vscode/package.json").read_text(encoding="utf-8"))
    core = re.search(r'^VERSION = "([^"]+)"', (HERE / "watch_core.py").read_text(encoding="utf-8"), re.M)[1]
    if package["version"] != core: sys.exit(f"versions differ: package.json {package['version']}, watch_core.py {core}")
    files = dict(contents())
    suffixes = sorted({P(name).suffix for name in files} | {".vsixmanifest"})
    if set(suffixes) - set(TYPES): sys.exit(f"unexpected file types: {set(suffixes) - set(TYPES)}")
    types = "".join(f'<Default Extension="{s}" ContentType="{TYPES[s]}"/>' for s in suffixes)
    head = {"extension.vsixmanifest": manifest(package).encode(),
            "[Content_Types].xml": f'<?xml version="1.0" encoding="utf-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{types}</Types>\n'.encode()}
    out = P(sys.argv[1]) if len(sys.argv) > 1 else HERE / "local_assets" / f"resume-then-review-{core}.vsix"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (head | files).items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(info, data)
    print(f"{out} ({out.stat().st_size // 1024} KB, {len(head | files)} files)")


if __name__ == "__main__": main()
