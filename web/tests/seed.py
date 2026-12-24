"""Creates a project with the offline demo, an experiment-sized history and one hostile trace, then serves it."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import faultline

home = Path(__file__).resolve().parents[1] / "test-results" / "seed"
shutil.rmtree(home, ignore_errors=True)
home.mkdir(parents=True)
exe = Path(sys.executable).with_name("faultline")


def run(*args: str, ok: tuple[int, ...] = (0,)) -> None:
    p = subprocess.run([exe, *args], cwd=home, capture_output=True, text=True)
    if p.returncode not in ok:
        sys.exit(f"faultline {' '.join(args)} failed:\n{p.stdout}{p.stderr}")


run("init")
run("demo", "--directory", str(home / "faultline_tests"))
run("test", ok=(0, 1))

os.chdir(home)
project = next(
    x.split(":")[1].strip(' "')
    for x in (home / "faultline.yaml").read_text().splitlines()
    if x.startswith("project:")
)
faultline.configure(home=home / ".faultline", project=project)


@faultline.tool
def lookup(q: str) -> dict:
    return {"html": '<img src=x onerror="window.pwned=1">', "q": q}


@faultline.tool(side_effect=True)
def broken(q: str) -> None:
    raise ValueError("<script>window.pwned=1</script>")


@faultline.task(name="<b>hostile</b>")
def hostile() -> str:
    lookup("[x](javascript:window.pwned=1)")
    try:
        broken("x")
    except ValueError:
        pass
    return "<script>window.pwned=1</script>"


with faultline.trace("long", label="long"):
    for i in range(1500):
        lookup(f"item {i}")
with faultline.trace("<b>hostile</b>"):
    hostile()
faultline.flush(30)
os.execv(exe, [str(exe), "serve", "--port", os.environ.get("PORT", "4477")])
