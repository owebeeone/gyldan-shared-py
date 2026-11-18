"""Build real wheels, install into a clean environment, and run native tests."""
import os
from pathlib import Path
import subprocess
import sys
import venv


def run(*args, cwd=None, environment=None):
    subprocess.run([str(x) for x in args], cwd=cwd, env=environment, check=True)


def main():
    root = Path(__file__).resolve().parents[1]
    build = Path(sys.argv[1]).resolve()
    fixture = Path(sys.argv[2]).resolve()
    compiler, generator, architectures = sys.argv[3:6]
    configuration, generator_platform, toolset = sys.argv[6:9]
    build.mkdir(parents=True, exist_ok=True)
    environment = build / "environment"
    if not (environment / "pyvenv.cfg").exists():
        venv.EnvBuilder(with_pip=True, symlinks=os.name != "nt").create(environment)
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("GYLDAN_ENABLE_LOGS", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["ASTICHI_LOWER_ENGINE"] = "python"
    env["CMAKE_BUILD_PARALLEL_LEVEL"] = "1"
    # Keep the worker-selected compiler/architecture in the wheel build too.
    env["CMAKE_GENERATOR"] = generator
    if generator_platform:
        env["CMAKE_GENERATOR_PLATFORM"] = generator_platform
    if toolset:
        env["CMAKE_GENERATOR_TOOLSET"] = toolset
    # Build scratch can live on a roomier volume without moving the native
    # database tests off the filesystem selected by the worker's TMPDIR.
    build_env = dict(env)
    if scratch := env.get("GYLDAN_SHARED_PY_BUILD_TMPDIR"):
        build_env.update(TMPDIR=scratch, TEMP=scratch, TMP=scratch)
    definitions = {"CMAKE_CXX_COMPILER": compiler}
    if architectures:
        definitions["CMAKE_OSX_ARCHITECTURES"] = architectures
    options = [f"-Ccmake.define.{key}={value}" for key, value in definitions.items()]
    options.append("-Ccmake.build-type=" + configuration)
    shared_options = [
        *options,
        f"-Ccmake.define.GYLDAN_DEPENDENCY_ROOT={root.parent}",
        "-Ccmake.define.GYLDAN_SHARED_PY_BUILD_TESTS=OFF",
    ]
    wheels = build / "wheels"
    wheels.mkdir(exist_ok=True)
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        root.parent / "gyldan-core-py", root.parent / "gyldan-python", environment=build_env)
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        *options, root.parent / "gyldan-validator", environment=build_env)
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        *shared_options, root, environment=build_env)
    run(python, "-m", "pip", "install", "--force-reinstall", *sorted(wheels.glob("*.whl")), "pytest>=8", environment=env)
    run(python, "-m", "pip", "check", environment=env)
    env["GYLDAN_SHARED_PY_FIXTURE"] = str(fixture)
    env["GYLDAN_SHARED_PY_JUNIT"] = str(build / "pytest.xml")
    run(python, "-I", "-c", "import gyldan_shared,sys,threading; "
        "assert 'gyldan_testing' not in sys.modules; "
        "assert 'gyldan_shared._native' not in sys.modules; "
        "assert len(threading.enumerate())==1", environment=env)
    run(python, root.parent / "gyldan-python" / "tools" / "compile_generator.py", "--check", environment=env)
    run(python, "-m", "pytest", "-q", "--import-mode=importlib", "-p", "no:cacheprovider",
        "--junitxml=" + str(build / "pytest.xml"), root / "tests", cwd=build, environment=env)


if __name__ == "__main__":
    main()
