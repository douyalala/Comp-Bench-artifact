"""Docker container management utilities for comp-bench."""

from __future__ import annotations

import shlex
import subprocess
import sys

from .config import (
    CONTAINER_PREFIX,
    DOCKER_IMAGES,
    LOCAL_BASE_IMAGES,
    REPO_MOUNT,
)


def _run(cmd: list[str], *, check: bool = True, capture: bool = False, **kwargs):
    """Run a subprocess, printing the command for transparency."""
    print(f"  [docker] {' '.join(cmd)}", file=sys.stderr)
    return subprocess.run(
        cmd,
        check=check,
        capture_output=capture,
        text=True,
        **kwargs,
    )


def container_name(instance_id: str) -> str:
    """Return the deterministic container name for an instance."""
    return f"{CONTAINER_PREFIX}-{instance_id}"


def container_exists(name: str) -> bool:
    """Check whether a container (running or stopped) already exists."""
    result = _run(
        ["docker", "ps", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}"],
        capture=True,
        check=False,
    )
    return name in result.stdout.strip().splitlines()


def container_running(name: str) -> bool:
    """Check whether a container is currently running."""
    result = _run(
        ["docker", "ps", "--filter", f"name=^/{name}$", "--format", "{{.Names}}"],
        capture=True,
        check=False,
    )
    return name in result.stdout.strip().splitlines()


def _image_exists_locally(image: str) -> bool:
    """Return True if *image* (name:tag) is present in the local Docker store."""
    result = _run(
        ["docker", "images", "-q", image],
        capture=True,
        check=False,
    )
    return bool(result.stdout.strip())


def ensure_base_image(project: str) -> str:
    """Return the local base image tag for *project*, or exit with instructions.

    Checks in order:
      1. ``LOCAL_BASE_IMAGES[project]``  (e.g. ``comp-bench-llvm:base``) — built by ``comp-bench init``
      2. ``DOCKER_IMAGES[project]``      (e.g. ``comp-bench-llvm``)      — legacy plain tag

    If neither is present locally, prints a clear error and exits.
    """
    base_tag = LOCAL_BASE_IMAGES.get(project)
    plain_tag = DOCKER_IMAGES.get(project, "")

    if base_tag and _image_exists_locally(base_tag):
        print(f"Base image found locally: {base_tag}")
        return base_tag

    if plain_tag and _image_exists_locally(plain_tag):
        print(f"Base image found locally (plain tag): {plain_tag}")
        return plain_tag

    raise SystemExit(
        f"[ERROR] Base image for project '{project}' not found locally.\n"
        f"Run the following command to build it first:\n\n"
        f"  comp-bench init -p {project}\n\n"
        f"If you have a local copy of the compiler source, use:\n\n"
        f"  comp-bench init -p {project} --repo-path /path/to/{project}\n"
    )


def ensure_container(
    instance_id: str,
    project: str,
    repo_path: str | None = None,
) -> str:
    """Create or start the Docker container for an instance.

    Args:
        instance_id: Unique identifier for the bug instance.
        project:     Project name (``gcc`` or ``llvm``).
        repo_path:   If provided, bind-mount this host path into the container
                     (manual / override mode).  If ``None``, use the repo
                     already baked into the base image (default mode).

    Returns the container name.
    """
    name = container_name(instance_id)

    # Prefer the base image; fall back to the plain local image
    image = ensure_base_image(project)

    mount_target = REPO_MOUNT[project]

    if container_exists(name):
        if not container_running(name):
            print(f"Starting existing container '{name}' ...")
            _run(["docker", "start", name])
        else:
            print(f"Container '{name}' is already running.")
        return name

    run_cmd = ["docker", "run", "-d", "--init", "--name", name]

    if repo_path:
        print(f"Creating container '{name}' (image={image}, bind-mount mode) ...")
        run_cmd += ["-v", f"{repo_path}:{mount_target}"]
    else:
        print(f"Creating container '{name}' (image={image}, base-image mode) ...")

    run_cmd += [image, "sleep", "infinity"]
    _run(run_cmd)
    return name


def docker_exec(
    container: str,
    cmd: str,
    *,
    workdir: str | None = None,
    check: bool = True,
    capture: bool = False,
    timeout: int | None = None,
) -> subprocess.CompletedProcess:
    """Execute a shell command inside a running container.

    Args:
        container: Container name.
        cmd: Shell command string to execute via ``bash -c``.
        workdir: Working directory inside the container.
        check: If True, raise on non-zero exit code.
        capture: If True, capture stdout/stderr (available as result.stdout/stderr).
        timeout: If set, wrap the command with ``timeout`` inside the container
                 so that the container-side process tree is killed on expiry.
                 Also applied as a host-side subprocess timeout (with extra grace).

    Returns:
        CompletedProcess with stdout/stderr.
    """
    docker_cmd = ["docker", "exec"]
    if workdir:
        docker_cmd += ["-w", workdir]
    if timeout is not None:
        # Use container-side timeout to ensure child processes are killed.
        # SIGTERM first, then SIGKILL after 5s grace period.
        wrapped_cmd = f"timeout --signal=TERM --kill-after=5 {timeout} bash -c {shlex.quote(cmd)}"
        docker_cmd += [container, "bash", "-c", wrapped_cmd]
        # Host-side timeout: extra 15s grace beyond container-side timeout
        return _run(docker_cmd, check=check, capture=capture, timeout=timeout + 15)
    else:
        docker_cmd += [container, "bash", "-c", cmd]
        return _run(docker_cmd, check=check, capture=capture)


def remove_container(instance_id: str) -> None:
    """Force-remove the container for an instance (if it exists)."""
    name = container_name(instance_id)
    if container_exists(name):
        print(f"Removing container '{name}' ...")
        _run(["docker", "rm", "-f", name], check=False)
