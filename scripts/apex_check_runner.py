"""Supervisor-defined repository checks in isolated Docker snapshots.

Container arguments originated in an ApexCode draft. Host policy, snapshot
validation and bounded execution were added during supervisory review.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

from scripts.apex_context import compact_json
from scripts.apex_implementation_io import apply_proposal, safe_path, snapshot
from scripts.apex_repository_tools import RepositoryTools, repository_file


def same_input(root, left, right):
    """Protect immutable inputs across case aliases and existing hard links."""
    first, second = safe_path(root, left), safe_path(root, right)
    if left.casefold() == right.casefold():
        return True
    return first.exists() and second.exists() and first.samefile(second)


def validate_profile(value):
    if not isinstance(value, dict) or set(value) != {
        "version",
        "image",
        "files",
        "checks",
    }:
        raise ValueError("Check profile requires version, image, files and checks")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Unsupported check profile version")
    image = value["image"]
    if not isinstance(image, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,199}", image
    ):
        raise ValueError("Invalid local container image")
    files = value["files"]
    if (
        not isinstance(files, list)
        or len(files) > 2000
        or any(not isinstance(p, str) for p in files)
        or len(set(files)) != len(files)
    ):
        raise ValueError("Check files must be unique relative paths")
    if not isinstance(value["checks"], dict) or not 1 <= len(value["checks"]) <= 8:
        raise ValueError("Define between one and eight named checks")
    checks = {}
    for name, check in value["checks"].items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name)
            or not isinstance(check, dict)
        ):
            raise ValueError("Invalid check ID or definition")
        if not {"argv"} <= set(check) or not set(check) <= {"argv", "cwd", "timeout"}:
            raise ValueError("Check fields are argv, optional cwd and timeout")
        argv = check["argv"]
        if (
            not isinstance(argv, list)
            or not 1 <= len(argv) <= 64
            or any(
                not isinstance(arg, str) or not arg or "\0" in arg or len(arg) > 4000
                for arg in argv
            )
        ):
            raise ValueError("Checks require explicit argument vectors")
        timeout, cwd = check.get("timeout", 30), check.get("cwd", ".")
        if type(timeout) is not int or not 1 <= timeout <= 120:
            raise ValueError("Check timeout must be between 1 and 120 seconds")
        if (
            not isinstance(cwd, str)
            or Path(cwd).is_absolute()
            or ".." in Path(cwd).parts
            or str(Path(cwd)) != cwd
        ):
            raise ValueError("Check cwd must be canonical and relative")
        checks[name] = {"argv": argv[:], "cwd": cwd, "timeout": timeout}
    return {"version": 1, "image": image, "files": files[:], "checks": checks}


def docker_check_args(image, snapshot_dir, name, cwd, argv):
    if "," in str(snapshot_dir):
        raise ValueError("Docker snapshot mount path must not contain commas")
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        "512m",
        "--cpus",
        "2",
        "--user",
        "65534:65534",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--mount",
        f"type=bind,source={snapshot_dir},target=/workspace,readonly",
        "--workdir",
        f"/workspace/{cwd}",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "HOME=/tmp",
        "--entrypoint",
        argv[0],
        image,
    ] + argv[1:]


def _execute(command, timeout):
    """Bound merged output and reap both the CLI and its owned container."""
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    chunks, size, reason = [], 0, ""
    started = time.monotonic()
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            eof = False
            while not eof:
                if time.monotonic() - started > timeout:
                    reason = "timeout"
                    break
                for key, _ in selector.select(timeout=0.1):
                    data = os.read(key.fileobj.fileno(), 8192)
                    if not data:
                        eof = True
                        break
                    size += len(data)
                    if size > 2 * 1024 * 1024:
                        reason = "output_limit"
                        break
                    chunks.append(data)
                if reason:
                    break
            if reason:
                process.kill()
            code = process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()
    output = b"".join(chunks).decode("utf-8", errors="replace")
    return {
        "status": "passed" if code == 0 and not reason else "failed",
        "exit_code": code,
        "reason": reason,
        "output": output,
        "elapsed_sec": time.monotonic() - started,
    }


def run_checks(
    root, proposal, profile, source_paths, output, budget=900, proposal_file_hash=None
):
    deadline = time.monotonic() + budget
    root = Path(root).resolve(strict=True)
    profile = validate_profile(
        profile
    )  # Capture policy before any model/code execution.
    output = safe_path(root, str(Path(output).relative_to(root)))
    if output.exists():
        raise ValueError("Check report already exists")
    if proposal.get("root") != str(root):
        raise ValueError("Proposal root mismatch")
    edits = {c["path"] for c in proposal["changes"]}
    if any(
        same_input(root, edit, protected)
        for edit in edits
        for protected in profile["files"]
    ):
        raise ValueError("Generated edits cannot replace acceptance checks")
    paths = sorted(set(source_paths) | set(profile["files"]) | edits)
    for path in paths:
        safe_path(root, path)
    artifacts = [output] + [
        Path(str(output) + "." + key + ".log") for key in profile["checks"]
    ]
    if any(str(path.relative_to(root)) in paths for path in artifacts):
        raise ValueError("Check report/log cannot overwrite source")
    report = {
        "status": "blocked",
        "intent": "verify",
        "proposal_sha256": proposal_file_hash,
        "proposal_content_sha256": hashlib.sha256(
            compact_json(proposal).encode()
        ).hexdigest(),
        "profile_sha256": hashlib.sha256(compact_json(profile).encode()).hexdigest(),
        "checks": [],
    }
    if shutil.which("docker") is None:
        return {
            **report,
            "suggested_response": "Docker isolation is unavailable; no host fallback",
        }
    try:
        image = subprocess.run(
            ["docker", "image", "inspect", profile["image"], "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("Docker did not return a pinned image ID")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return {
            **report,
            "suggested_response": "Docker isolation/image unavailable: "
            + str(error)[:500],
        }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="apex-check-", dir=output.parent
    ) as directory:
        candidate = Path(directory)
        candidate.chmod(0o755)
        baseline, total = {}, 0
        for path in paths:
            source = safe_path(root, path)
            if not source.exists():
                if path not in edits:
                    raise ValueError(f"Missing check dependency: {path}")
                baseline[path] = None
                continue
            text, digest = repository_file(root, path, set(paths))
            total += len(text.encode("utf-8"))
            if total > 8 * 1024 * 1024:
                raise ValueError("Snapshot exceeds byte budget")
            baseline[path] = digest
            target = safe_path(candidate, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            target.chmod(0o755 if source.stat().st_mode & 0o111 else 0o644)
        apply_proposal(candidate, {**proposal, "root": str(candidate)})
        report.update(
            image_id=image,
            baseline=baseline,
            snapshot_sha256=hashlib.sha256(
                compact_json(
                    {p: snapshot(safe_path(candidate, p)) for p in paths}
                ).encode()
            ).hexdigest(),
        )
        scope_validator = RepositoryTools(candidate, [])
        for check_id, check in profile["checks"].items():
            cwd = scope_validator._scope(check["cwd"])
            if not cwd.is_dir():
                raise ValueError("Check cwd is not a snapshot directory")
            name = "apex-check-" + uuid4().hex
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    outcome = {
                        "status": "failed",
                        "exit_code": None,
                        "reason": "time_budget",
                        "output": "Check time budget exhausted",
                        "elapsed_sec": 0,
                    }
                else:
                    outcome = _execute(
                        docker_check_args(
                            image, candidate, name, check["cwd"], check["argv"]
                        ),
                        min(check["timeout"], remaining),
                    )
            finally:
                subprocess.run(
                    ["docker", "rm", "-f", name], capture_output=True, timeout=5
                )
            log = safe_path(
                root, str(output.relative_to(root)) + "." + check_id + ".log"
            )
            with log.open("x", encoding="utf-8") as stream:
                stream.write(outcome.pop("output"))
            report["checks"].append(
                {
                    "check_id": check_id,
                    "argv": check["argv"],
                    "log": str(log),
                    **outcome,
                }
            )
        report["status"] = (
            "ready_to_apply"
            if all(c["status"] == "passed" for c in report["checks"])
            else "failed"
        )
        report["suggested_response"] = (
            "Review and apply the exact verified proposal"
            if report["status"] == "ready_to_apply"
            else "Use recorded check failures for a revised proposal"
        )
    with output.open("x", encoding="utf-8") as stream:
        stream.write(compact_json(report) + "\n")
    return report


def _edit_fingerprint(proposal):
    edits = sorted(
        (change["path"], change["content"]) for change in proposal["changes"]
    )
    return hashlib.sha256(compact_json(edits).encode()).hexdigest()


def verify_and_repair(
    root,
    result,
    profile,
    source_paths,
    files,
    contexts,
    endpoint,
    model,
    max_repairs=2,
    *,
    symbols=None,
    requirements=(),
):
    """Use only observed check failures for bounded, explicitly audited repairs."""
    import io
    from contextlib import redirect_stdout
    from scripts.apex_implement import generate_proposal
    from scripts.apex_model_audit import capture_model_calls, model_deadline
    from scripts.apex_symbol_edit import project

    if type(max_repairs) is not int or not 0 <= max_repairs <= 3:
        raise ValueError("max_repairs must be between zero and three")
    profile = validate_profile(profile)
    root = Path(root).resolve(strict=True)
    deadline = time.monotonic() + max(0, 900 - result.get("elapsed_sec", 0))
    original = Path(result["proposal"])
    checked_edits = set()
    symbols = symbols or {}
    for attempt in range(max_repairs + 1):
        proposal_path = Path(result["proposal"])
        with proposal_path.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("Proposal exceeds byte budget")
        proposal = json.loads(raw)
        if snapshot(proposal_path) != result["proposal_sha256"]:
            raise ValueError("Proposal changed after generation; refuse verification")
        report_path = Path(str(proposal_path) + ".checks.json")
        if deadline <= time.monotonic():
            return {
                **result,
                "status": "blocked",
                "suggested_response": "Work time budget exhausted",
            }
        checked_edits.add(_edit_fingerprint(proposal))
        report = run_checks(
            root,
            proposal,
            profile,
            source_paths,
            report_path,
            deadline - time.monotonic(),
            proposal_file_hash=result["proposal_sha256"],
        )
        if not report_path.exists():
            report_path.parent.mkdir(parents=True, exist_ok=True)
            with report_path.open("x", encoding="utf-8") as stream:
                stream.write(compact_json(report) + "\n")
        result = {
            **result,
            "status": report["status"],
            "verification": str(report_path),
            "suggested_response": report["suggested_response"],
        }
        if report["status"] in {"ready_to_apply", "blocked"} or attempt == max_repairs:
            return result
        failures = []
        failed_checks = [
            check for check in report["checks"] if check["status"] != "passed"
        ]
        excerpt_limit = min(4000, 6000 // max(1, len(failed_checks)))
        for check in failed_checks:
            log = safe_path(root, str(Path(check["log"]).relative_to(root)))
            with log.open("rb") as stream:
                data = stream.read(excerpt_limit + 1)
                if len(data) > excerpt_limit:
                    head_size = excerpt_limit // 3
                    stream.seek(-(excerpt_limit - head_size), os.SEEK_END)
                    data = (
                        data[:head_size]
                        + b"\n[omitted middle of check log]\n"
                        + stream.read(excerpt_limit - head_size)
                    )
            excerpt = data.decode("utf-8", errors="replace")
            failures.append(
                {
                    "check_id": check["check_id"],
                    "exit_code": check["exit_code"],
                    "reason": check["reason"],
                    "output_excerpt": excerpt,
                }
            )
        next_proposal = original.with_name(
            original.stem + f".repair-{attempt + 1}" + original.suffix
        )
        next_receipt = Path(str(next_proposal) + ".receipt.json")
        if next_proposal.exists() or next_receipt.exists():
            raise ValueError("Repair artifacts already exist; use a new output path")
        inputs = set(source_paths) | set(files) | set(contexts) | set(profile["files"])
        for artifact in (next_proposal, next_receipt):
            if str(artifact.relative_to(root)) in inputs:
                raise ValueError(
                    "Repair artifacts cannot overwrite source or acceptance files"
                )
        try:
            with (
                capture_model_calls() as calls,
                model_deadline(max(0, deadline - time.monotonic())),
            ):
                with redirect_stdout(io.StringIO()):
                    repaired = generate_proposal(
                        root,
                        proposal["task"],
                        files,
                        contexts,
                        next_proposal,
                        endpoint,
                        model,
                        repair={
                            "pinned_requirements": list(requirements),
                            "observed_check_failures": failures,
                            "candidate_files": [
                                {
                                    "path": change["path"],
                                    "content": (
                                        project(
                                            change["content"], symbols[change["path"]]
                                        )
                                        if change["path"] in symbols
                                        else change["content"]
                                    ),
                                }
                                for change in proposal["changes"]
                            ],
                        },
                        symbols=symbols,
                    )
        except (OSError, ValueError) as error:
            return {
                **result,
                "suggested_response": f"ApexCode could not produce a valid repair: {error}",
                "model_calls": result["model_calls"] + calls,
            }
        if not calls:
            raise ValueError("No ApexCode repair invocation was recorded")
        previous = result
        duplicate = _edit_fingerprint(repaired) in checked_edits
        result = {
            **result,
            "status": "proposed",
            "intent": "propose",
            "proposal": str(next_proposal),
            "proposal_sha256": snapshot(next_proposal),
            "receipt": str(next_receipt),
            "model_calls": result["model_calls"] + calls,
        }
        if duplicate:
            reason = "ApexCode repeated a failed edit; stopped without rerunning checks"
            rejected = {
                **result,
                "status": "failed",
                "intent": "verify",
                "verification": None,
                "suggested_response": reason,
            }
            with next_receipt.open("x", encoding="utf-8") as stream:
                stream.write(compact_json(rejected) + "\n")
            return {
                **previous,
                "suggested_response": reason,
                "model_calls": result["model_calls"],
                "rejected_repair_receipt": str(next_receipt),
            }
        with next_receipt.open("x", encoding="utf-8") as stream:
            stream.write(compact_json(result) + "\n")
    return result
