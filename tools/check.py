"""Prepare installed wheels at build time and run the native tests from them."""
import os
from pathlib import Path
import subprocess
import sys
import venv


def run(*args, cwd=None, environment=None):
    subprocess.run([str(x) for x in args], cwd=cwd, env=environment, check=True)


def prepare(root, build, environment, python, env, compiler, generator,
            architectures, configuration, generator_platform, toolset):
    ready = build / "ready"
    ready.unlink(missing_ok=True)
    if not (environment / "pyvenv.cfg").exists():
        # Copy the interpreter on every platform. A symlinked venv created from
        # WSL on a Windows drive leaves WSL-only links that Windows tools cannot
        # read or copy.
        venv.EnvBuilder(with_pip=True, symlinks=False).create(environment)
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
    for wheel in wheels.glob("*.whl"):
        wheel.unlink()
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        root.parent / "gyldan-core-py", root.parent / "gyldan-python",
        root.parent / "gyldan-test-py", environment=build_env)
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        *options, root.parent / "gyldan-validator", environment=build_env)
    run(python, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", wheels,
        *shared_options, root, environment=build_env)
    run(python, "-m", "pip", "install", "--force-reinstall", *sorted(wheels.glob("*.whl")), "pytest>=8", environment=env)
    run(python, "-m", "pip", "check", environment=env)
    ready.touch()


def test(root, build, python, env, fixture):
    if not (build / "ready").is_file():
        raise SystemExit("Build the Shared Python test wheels before running CTest")
    env["GYLDAN_SHARED_PY_FIXTURE"] = str(fixture)
    report = env.get("GCI_TEST_REPORT")
    junit = Path(report).with_suffix(".pytest.xml") if report else build / "pytest.xml"
    junit.unlink(missing_ok=True)
    env["GYLDAN_SHARED_PY_JUNIT"] = str(junit)
    run(python, "-I", "-c", "import gyldan_shared,sys,threading; "
        "assert 'gyldan_testing' not in sys.modules; "
        "assert 'gyldan_shared._native' not in sys.modules; "
        "assert len(threading.enumerate())==1", environment=env)
    run(python, root.parent / "gyldan-python" / "tools" / "compile_generator.py", "--check", environment=env)
    # The default prepend import mode puts only the tests directory on the
    # path, so migration tests share their sibling helper modules, each loaded
    # once under its own name. The installed wheels still provide every package.
    run(python, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        "--junitxml=" + str(junit), root / "tests", cwd=build, environment=env)


def main():
    root = Path(__file__).resolve().parents[1]
    action, directory, *arguments = sys.argv[1:]
    build = Path(directory).resolve()
    environment = build / "environment"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("GYLDAN_ENABLE_LOGS", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["ASTICHI_LOWER_ENGINE"] = "python"
    if action == "prepare":
        prepare(root, build, environment, python, env, *arguments)
    elif action == "test":
        test(root, build, python, env, *arguments)
    else:
        raise SystemExit("Expected prepare or test")


if __name__ == "__main__":
    main()
