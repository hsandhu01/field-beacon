import shutil
from pathlib import Path

source, target = Path("web"), Path("dist")
if not (source / "trace.json").is_file():
    raise SystemExit("Generate the verified replay first: python3 -m field_beacon export-demo")
if target.exists():
    shutil.rmtree(target)
shutil.copytree(source, target)
print("Built dist/ with recorded simulation data. Hardware services run separately.")
